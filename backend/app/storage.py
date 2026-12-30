"""The folder where everything is saved: which one it is, what is in it, and moving to another one.

Nothing is ever deleted from the old folder. The new one counts only once everything is there and checked,
and `stories.db` gets its name there last, so a move that was cut short can't be taken for a finished one."""
import asyncio
import ctypes
import json
import logging
import os
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .config import DB_NAME, Config
from .fetch import remove, rename
from .parts import Places, folder_size, long, put, same_drive
from .power import AGAIN, CLOSED, making, own_page
from .store import SCHEMA_VERSION, Invalid

log = logging.getLogger("storyteller.storage")

OWN = "StorytellerAI"  # the folder made inside one that holds other things
MARK = "storyteller-move.txt"  # stands in a folder while things are copied there
PART = DB_NAME + ".part"
SPARE = 50 * 1024 * 1024  # room that has to stay free
SYNCED = ("onedrive", "dropbox", "google drive", "googledrive", "icloud")


class Stopped(Exception):
    pass


class PathBody(BaseModel):
    path: str = Field(max_length=1000)
    tools: bool = True  # move the tools and models too


# --- looking ---

def read(text: str) -> Path:
    """What the player typed or pasted. Explorer puts quotes around a copied path."""
    text = text.strip().strip('"').strip()
    path = Path(os.path.expandvars(text))
    if not text or not path.is_absolute():
        raise Invalid("Write the whole path of the folder, such as D:\\Stories.")
    try:
        path = path.resolve()
        if path.exists() and not path.is_dir():
            raise Invalid("That is a file, not a folder.")
        nearest(path)
    except (OSError, ValueError) as exc:
        raise Invalid(f"That path can't be used: {exc}") from exc
    return path


def nearest(path: Path) -> Path:
    """The folder itself or the closest one above it that exists."""
    for p in (path, *path.parents):
        if p.is_dir():
            return p
    raise Invalid(f"There is no drive {path.anchor} at the moment.")


def in_it(db: Path) -> dict | None:
    """What a stories.db holds, without changing it. None if there is none. Says why, if it can't be used."""
    if not db.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as con:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                return {"stories": 0, "last": None, "why": "It was made by a newer version of this app."}
            count, last = con.execute("SELECT count(*), max(updated_at) FROM stories").fetchone()
            return {"stories": count, "last": last, "why": "" if version else "It wasn't made by this app."}
    except sqlite3.Error:
        return {"stories": 0, "last": None, "why": "It can't be read as stories of this app."}


def files(folder: Path) -> list[Path]:
    """Everything of the app in a folder except the database, relative to it."""
    found = [p for name in ("images", "voices", "backups") for p in (folder / name).rglob("*") if p.is_file()]
    found += [p for p in folder.glob("*-lists.json") if p.is_file()]
    # Packed for a download that was cut off; nothing the player has.
    return sorted(p.relative_to(folder) for p in found if not p.name.startswith("export-"))


def sizes(db: Path) -> dict:
    folder = db.parent
    out = {"stories": 0, "pictures": 0, "videos": 0, "voices": 0, "backups": 0}
    for name in ("", "-wal", "-journal"):
        if (p := db.with_name(db.name + name)).is_file():
            out["stories"] += p.stat().st_size
    for p in files(folder):
        kind = p.parts[0] if p.parts[0] in ("backups", "voices") else "videos" if p.suffix == ".mp4" else "pictures"
        out[kind] += (folder / p).stat().st_size
    return out


def remote(path: Path) -> bool:
    if str(path).startswith("\\\\"):
        return True
    return os.name == "nt" and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4


def free_for_us(folder: Path) -> bool:
    """Empty, not there yet, or left over from a move that was cut short."""
    if not folder.exists():
        return True
    inside = [p.name for p in folder.iterdir()]
    return not inside or (MARK in inside and DB_NAME not in inside)


# --- tools and models from the Install page ---

BIG = ("tools", "models")


def big_size(folder: Path) -> int:
    return sum(folder_size(folder / n) for n in BIG)


def pieces(folder: Path) -> list[Path]:
    """What is moved in one go. Python stands alone, because the app itself may be running on it."""
    out = []
    for name in BIG:
        if (folder / name).is_dir():
            out += [p.relative_to(folder) for p in sorted((folder / name).iterdir())]
    return out


def in_use(path: Path) -> bool:
    return Path(sys.base_prefix).resolve().is_relative_to(path.resolve())


def look(config: Config, text: str) -> dict:
    """What choosing this folder would mean. Changes nothing."""
    path, now = read(text), config.db_path.parent.resolve()
    if path == now:
        raise Invalid("Everything is saved in that folder already.")
    try:
        there = next((p for p in (path, path / OWN) if (p / DB_NAME).is_file() and p != now), None)
        target = path if free_for_us(path) else path / OWN
        why = ""
        if target.is_relative_to(now):
            why = "That folder is inside the one in use. Choose one outside of it."
        elif now.is_relative_to(target):
            why = "The folder in use is inside that one. Choose another one."
        elif not free_for_us(target):
            why = f"{target} already holds something. Choose another folder, or an empty one."
        needed = sum(sizes(config.db_path).values())
        big = big_size(now)
        quick = bool(big) and same_drive(nearest(target), now)
        free = shutil.disk_usage(nearest(target)).free
    except OSError as exc:
        raise Invalid(f"That folder can't be opened: {exc.strerror or exc}") from exc
    if not why and free < needed + SPARE:
        why = f"There isn't enough room: {round(needed / 1e6):,} MB are needed and {round(free / 1e6):,} MB are free."
    with_big = needed + (0 if quick else big)
    no_big = "" if why or free >= with_big + SPARE else f"There isn't enough room for them: {round(with_big / 1e9):,} GB are needed and {round(free / 1e9):,} GB are free."
    warn = []
    if remote(path):
        warn.append("That is a network drive. If the connection breaks while the app saves, the stories can be damaged. A drive of this PC is safer.")
    if any(s in part.lower() for part in path.parts for s in SYNCED):
        warn.append("A program copies that folder to the internet. Your stories would leave this PC, and copying while the app saves can damage them.")
    return {"path": str(path), "move": {"to": str(target), "why": why, "needed": needed, "free": free, "tools": big, "quick": quick, "no_tools": no_big},
            "use": {"folder": str(there), **in_it(there / DB_NAME)} if there else None, "warnings": warn}


# --- the choice ---

def choose(config: Config, folder: Path, before: Path | None) -> None:
    """Written beside the old note and then put in its place, so that there is always a whole one."""
    new = config.choice_file.with_name(config.choice_file.name + ".new")
    with open(new, "w", encoding="utf-8") as out:
        json.dump({"folder": str(folder), "before": str(before) if before else None}, out, ensure_ascii=False, indent=1)
        out.flush()
        os.fsync(out.fileno())
    os.replace(new, config.choice_file)


def use(config: Config, text: str) -> Path:
    path = read(text)
    folder = next((p for p in (path, path / OWN) if (p / DB_NAME).is_file()), None)
    if not folder:
        raise Invalid(f"There is no {DB_NAME} in that folder, so there are no stories to use.")
    if why := in_it(folder / DB_NAME)["why"]:
        raise Invalid(f"The {DB_NAME} in that folder can't be used. {why}")
    before = config.db_path.parent.resolve()
    choose(config, folder, before if before != folder else None)
    return folder


# --- moving ---

class Move:
    """Copies everything in a thread of its own."""

    def __init__(self, db: Path, target: Path, tools: bool = True):
        self.tools = tools
        self._renamed: list[Path] = []
        self.db, self.source, self.target = db, db.parent, target
        self.total, self.done = 0, 0
        self.stop = threading.Event()
        self._made: list[Path] = []

    def _step(self) -> None:
        if self.stop.is_set():
            raise Stopped

    def _folder(self, path: Path) -> None:
        missing = [p for p in (path, *path.parents) if not os.path.exists(long(p))]
        os.makedirs(long(path), exist_ok=True)
        self._made += reversed(missing)

    def _copy(self, name: Path) -> None:
        here, there = self.source / name, self.target / name
        self._folder(there.parent)
        self._made.append(there)
        with open(long(here), "rb") as a, open(long(there), "wb") as b:
            while block := a.read(1 << 20):
                self._step()
                b.write(block)
                self.done += len(block)
            b.flush()
            os.fsync(b.fileno())
        shutil.copystat(long(here), long(there))

    def _same(self, name: Path) -> bool:
        here, there = self.source / name, self.target / name
        if os.path.getsize(long(here)) != os.path.getsize(long(there)):
            return False
        with open(long(here), "rb") as a, open(long(there), "rb") as b:
            while block := a.read(1 << 20):
                self._step()
                if block != b.read(1 << 20):
                    return False
        return True

    def _database(self) -> None:
        part = self.target / PART
        self._made.append(part)
        with closing(sqlite3.connect(self.db)) as here:
            for _ in range(5):
                state = here.execute("PRAGMA data_version").fetchone()
                part.unlink(missing_ok=True)
                with closing(sqlite3.connect(part)) as there:
                    here.backup(there, pages=2000, progress=lambda *_: self._step())
                    if there.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or counts(here) != counts(there):
                        raise OSError("The copy of the stories isn't the same as the original.")
                if here.execute("PRAGMA data_version").fetchone() == state:
                    break
            else:
                raise OSError("The stories were being changed all the time.")
        self._made.append(self.target / DB_NAME)
        os.replace(part, self.target / DB_NAME)

    def _big(self) -> tuple[list[Path], list[Path]]:
        """(what only gets another name, what is copied file by file)"""
        if not self.tools:
            return [], []
        quick = same_drive(self.source, self.target)
        whole, single = [], []
        for piece in pieces(self.source):
            if quick and not in_use(self.source / piece):
                whole.append(piece)
            elif (self.source / piece).is_file():
                single.append(piece)
            else:
                top = long(self.source / piece)
                single += [piece / os.path.relpath(os.path.join(place, n), top) for place, _, names in os.walk(top) for n in names]
        return whole, single

    def _notes(self) -> None:
        """What is installed, and the lists. Tools that stay behind are used where they are."""
        for name in ("install.json", "install-list.json"):
            if (self.source / name).is_file():
                self._copy(Path(name))
        if not self.tools and pieces(self.source) and (self.target / "install.json").is_file():
            put(self.target / "install.json", {**json.loads((self.target / "install.json").read_text(encoding="utf-8")), "root": str(self.source.resolve())})

    def run(self) -> None:
        try:
            self._folder(self.target)
            if not (self.target / MARK).exists():  # else it is from a move that was cut short, and says so further on
                self._made.append(self.target / MARK)
            (self.target / MARK).write_text("StorytellerAI is copying its files here. If this stays, the copying was cut short, and this folder can be deleted.\n", encoding="utf-8")
            whole, big = self._big()
            names = [*files(self.source), *big]
            self.total = sum(os.path.getsize(long(self.source / n)) for n in names) + self.db.stat().st_size
            for name in names:
                self._copy(name)
            for name in names:
                if not self._same(name):
                    raise OSError(f"The copy of {name} isn't the same as the original.")
            self._step()
            self._notes()
            for piece in whole:
                self._step()
                self._folder((self.target / piece).parent)
                rename(self.source / piece, self.target / piece)
                self._renamed.append(piece)
            self._database()
            (self.target / MARK).unlink()
        except BaseException:
            self.clean()
            raise

    def clean(self) -> None:
        """Takes away what this move made, and nothing else."""
        while self._renamed:
            piece = self._renamed.pop()
            try:
                rename(self.target / piece, self.source / piece)
            except OSError:
                log.exception("%s couldn't be put back", piece)
        for path in reversed(self._made):
            try:
                where = long(path)
                if os.path.isdir(where):
                    os.rmdir(where)
                elif os.path.exists(where):
                    os.remove(where)
            except OSError:
                pass  # not empty, or the drive is gone


def counts(con: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return {n: con.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for n in names}


def told(exc: BaseException) -> str:
    if isinstance(exc, OSError) and (exc.errno == 28 or getattr(exc, "winerror", None) in (39, 112)) or "disk is full" in str(exc):
        return "The drive is full."
    if isinstance(exc, PermissionError):
        return "Windows doesn't let the app write into that folder."
    return getattr(exc, "strerror", None) or str(exc) or type(exc).__name__


class Still:
    """While everything is copied nothing may change, or the change would stay behind in the old folder."""

    def __init__(self, app, storage: "Storage"):
        self.app, self.storage = app, storage

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD") or scope["path"].startswith("/api/storage/"):
            return await self.app(scope, receive, send)
        if self.storage.still:
            answer = JSONResponse({"code": "moving", "detail": "Everything is being copied to another folder. Wait until that is done."}, status_code=409)
            return await answer(scope, receive, send)
        self.storage.changing += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.storage.changing -= 1


class Storage:
    def __init__(self, app: FastAPI, config: Config, cards, generator, queue):
        self.app, self.config, self.cards, self.generator, self.queue = app, config, cards, generator, queue
        self.still = False
        self.changing = 0  # requests that may be saving something
        self.move: Move | None = None
        self.error = ""
        self._big = (0.0, 0, 0)  # when it was counted, tools and models here, and those left in the folder before
        self._task: asyncio.Task | None = None

    def big(self) -> tuple[int, int]:
        """Bytes of tools and models here, and of an old copy that can go."""
        if self._big[0] and (self.move or time.monotonic() - self._big[0] < 60):
            return self._big[1:]
        here = self.config.db_path.parent
        self._big = (time.monotonic(), big_size(here), big_size(old) if (old := self._old_tools()) else 0)
        return self._big[1:]

    def _old_tools(self) -> Path | None:
        """The folder before, if the app's tools there are only a copy now."""
        here = self.config.db_path.parent.resolve()
        before = Path(self.config.before) if self.config.before else None
        try:
            if not before or before.resolve() == here or not (before / "install.json").is_file() or not (here / "install.json").is_file() or not pieces(before):
                return None
            if Places(here, self.config.work).root != here or not all(os.path.exists(long(here / p)) for p in pieces(before)):
                return None
            return before
        except OSError:
            return None

    async def delete_old_tools(self) -> None:
        old = await asyncio.to_thread(self._old_tools)
        if not old:
            raise Invalid("There is no old copy of tools and models.")
        for piece in pieces(old):
            if not in_use(old / piece):
                await asyncio.to_thread(remove, old / piece)
        for name in BIG:
            try:
                (old / name).rmdir()
            except OSError:
                pass  # the Python the app is running on is still there
        self._big = (0.0, 0, 0)

    def view(self) -> dict:
        c = self.config
        tools, old = self.big()
        return {
            "folder": str(c.db_path.parent.resolve()), "sizes": {**sizes(c.db_path), "tools": tools}, "old_tools": old, "before": c.before,
            "fixed": "The variable STORYTELLER_DB says where everything is saved, so it can't be changed here." if c.fixed
            else "" if self.app.state.leave else "The app wasn't started with start.bat, so it can't start again by itself. Start it with that to change the folder.",
            "moving": {"to": str(self.move.target), "done": self.move.done, "total": self.move.total} if self.move else None, "error": self.error,
        }

    def _may_change(self) -> None:
        if self.app.state.installer.active:
            raise Invalid("Something is being installed. Pause that first.")
        if why := self.view()["fixed"]:
            raise Invalid(why)
        if self.still:
            raise Invalid("Everything is being copied already.")
        if found := making(self.generator, self.queue):
            raise Invalid(f"The app is making {' and '.join(found)}. Wait until that is done, or stop it.")
        if self.changing:
            raise Invalid("The app is still saving something. Try again in a moment.")

    async def _hold(self) -> bool:
        """Nothing changes from here on. Gives back whether the models were resting already."""
        rested, self.still, self.cards.resting = self.cards.resting, True, True
        await self.generator.stop_all()
        await self.app.state.installer.let_go()  # programs that run can't be moved
        return rested

    def _let_go(self, rested: bool) -> None:
        self.still, self.cards.resting = False, rested
        if not rested:
            self.queue.wake()
        self._settling = asyncio.get_running_loop().create_task(self.app.state.installer.ollama.settle())

    def _again(self) -> None:
        asyncio.get_running_loop().call_later(0.3, self.app.state.leave, AGAIN)

    async def begin(self, text: str, tools: bool = True) -> None:
        self._may_change()
        found = look(self.config, text)["move"]
        if why := found["why"] or tools and found["no_tools"]:
            raise Invalid(why)
        self.error = ""
        self.move = Move(self.config.db_path, Path(found["to"]), tools)
        self._task = asyncio.create_task(self._run(await self._hold()))

    async def _run(self, rested: bool) -> None:
        move = self.move
        try:
            await asyncio.to_thread(move.run)
            try:
                choose(self.config, move.target, self.config.db_path.parent.resolve())
            except OSError:
                await asyncio.to_thread(move.clean)
                raise
        except Stopped:
            self.error = "Stopped. Everything is still saved in the folder from before."
        except Exception as exc:
            log.exception("Moving everything failed")
            self.error = f"That didn't work: {told(exc).rstrip('.')}. Everything is still saved in the folder from before."
        else:
            return self._again()  # stays still until the app has started again
        self.move = None
        self._let_go(rested)

    async def switch(self, text: str) -> None:
        self._may_change()
        rested = await self._hold()
        try:
            use(self.config, text)
        except BaseException:
            self._let_go(rested)
            raise
        self._again()

    async def close(self) -> None:
        if self._task and not self._task.done():
            self.move.stop.set()
            await asyncio.wait({self._task})


def add_storage(app: FastAPI, config: Config, cards, generator, queue) -> Storage:
    storage = Storage(app, config, cards, generator, queue)
    app.state.storage = storage
    app.add_middleware(Still, storage=storage)

    @app.get("/api/storage")
    def show():
        return storage.view()

    @app.post("/api/storage/look")
    def look_at(body: PathBody, request: Request):
        own_page(request)
        return look(config, body.path)

    @app.post("/api/storage/open")
    def open_folder(request: Request):
        own_page(request)
        os.startfile(config.db_path.parent.resolve())
        return {}

    @app.post("/api/storage/move")
    async def move(body: PathBody, request: Request):
        own_page(request)
        await storage.begin(body.path, body.tools)
        return {"boot": app.state.boot}

    @app.post("/api/storage/cancel")
    async def cancel(request: Request):
        own_page(request)
        if storage.move:
            storage.move.stop.set()
        return {}

    @app.post("/api/storage/delete-old-tools")
    async def delete_old_tools(request: Request):
        own_page(request)
        await storage.delete_old_tools()
        return {}

    @app.post("/api/storage/use")
    async def use_it(body: PathBody, request: Request):
        own_page(request)
        await storage.switch(body.path)
        return {"boot": app.state.boot}

    return storage


# --- when the folder isn't there ---

def away(config: Config) -> FastAPI:
    """In place of the app while its folder is missing. It never makes a new, empty one."""
    import html
    import uuid
    app = FastAPI(title=OWN)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.state.leave, boot = None, uuid.uuid4().hex

    @app.exception_handler(Invalid)
    async def invalid(_: Request, exc: Invalid):
        return JSONResponse({"code": "invalid", "detail": str(exc)}, status_code=400)

    def go(code: int) -> dict:
        asyncio.get_running_loop().call_later(0.3, app.state.leave, code)
        return {"boot": boot}

    @app.get("/api/health")
    async def health():
        return {"app": "storyteller", "boot": boot, "built": []}

    @app.post("/api/away/again")
    async def again(request: Request):
        own_page(request)
        if why := Config(choice_file=config.choice_file).problem:
            raise Invalid(f"Still not there. {why}")
        return go(AGAIN)

    @app.post("/api/away/use")
    async def use_it(body: PathBody, request: Request):
        own_page(request)
        use(config, body.path)
        return go(AGAIN)

    @app.post("/api/away/exit")
    async def leave(request: Request):
        own_page(request)
        return go(CLOSED)

    @app.get("/{path:path}")
    async def page(path: str):
        if path.startswith("api/"):
            return JSONResponse({"code": "away", "detail": config.problem}, status_code=503)
        home = config.home / DB_NAME
        other = ""
        if (held := in_it(home)) and not held["why"]:
            last = datetime.fromisoformat(held["last"]).astimezone().strftime("%d %B %Y, %H:%M") if held["last"] else ""
            other = (f"<p>There are also stories in <code>{html.escape(str(home.parent))}</code>: {held['stories']}{f', last played {last}' if last else ''}. "
                     f"They may be older than the ones you miss.</p><button data-use=\"{html.escape(str(home.parent))}\">Use those</button>")
        return HTMLResponse(AWAY.replace("{why}", html.escape(config.problem)).replace("{other}", other), headers={"Cache-Control": "no-store"})

    return app


AWAY = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Your stories aren't there</title>
<style>
:root { color-scheme: dark; } body { background: #14171c; color: #e6e3dc; font: 1rem/1.6 "Segoe UI", sans-serif; margin: 0; }
main { max-width: 40rem; margin: 4rem auto; padding: 0 1.5rem; } h1 { font: 700 1.8rem Georgia, serif; } code { word-break: break-all; } p { overflow-wrap: anywhere; }
button { font: inherit; padding: .45rem .9rem; border-radius: 6px; border: 1px solid #59606c; background: #20252d; color: inherit; cursor: pointer; }
button.first { background: #d9a441; color: #14171c; border-color: #d9a441; font-weight: 600; } input { font: inherit; padding: .45rem .6rem; border-radius: 6px; border: 1px solid #59606c; background: #14171c; color: inherit; flex: 1; min-width: 14rem; }
.row { display: flex; flex-wrap: wrap; gap: .6rem; margin: 1rem 0; } section { border-top: 1px solid #343a44; margin-top: 1.6rem; padding-top: .6rem; } #said { color: #f0a090; }
</style></head><body><main>
<h1>The folder with your stories isn't there</h1>
<p>{why}</p>
<p>If it is on a drive you can unplug, connect the drive and try again. Nothing was changed, and no new folder was made.</p>
<div class="row"><button class="first" data-do="again">Try again</button><button data-do="exit">Exit</button></div>
<p id="said" role="alert"></p>
<section><form><label for="path">Is the folder somewhere else now?</label><div class="row"><input id="path" placeholder="E:\\Stories" required><button>Use this folder</button></div></form></section>
<section>{other}</section>
</main><script>
const said = document.getElementById("said"), wait = (ms) => new Promise((r) => setTimeout(r, ms));
async function ask(what, body) {
  said.textContent = "";
  let boot;
  try {
    const r = await fetch("/api/away/" + what, { method: "POST", headers: { "Content-Type": "application/json", "X-StoryTeller": "1" }, body: JSON.stringify(body || {}) });
    const data = await r.json();
    if (!r.ok) return void (said.textContent = data.detail || "That didn't work.");
    boot = data.boot;
  } catch { return void (said.textContent = "StorytellerAI isn't running any more. Start it again with start.bat."); }
  document.querySelector("main").innerHTML = what === "exit" ? "<h1>StorytellerAI is closed</h1><p>You can close this tab.</p>" : "<h1>Restarting…</h1>";
  while (what !== "exit") {
    await wait(1000);
    const now = await fetch("/api/health", { cache: "no-store" }).then((r) => r.json()).catch(() => null);
    if (now && now.boot !== boot) return location.reload();
  }
}
document.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b?.dataset.do) ask(b.dataset.do); else if (b?.dataset.use) ask("use", { path: b.dataset.use }); });
document.querySelector("form").addEventListener("submit", (e) => { e.preventDefault(); ask("use", { path: document.getElementById("path").value }); });
</script></body></html>
"""
