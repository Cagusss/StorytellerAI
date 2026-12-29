"""Installs what the player ticks: a queue that goes on while the page is closed, a real test at the end, and the way back."""
import asyncio
import ctypes
import logging
import os
import platform
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from . import fetch, images, own_ollama, package
from .config import ROOT, Config
from .fetch import NO_WINDOW, Failed, Refused, Stopped, Work, aside
from .images import ImageError
from .llm import ChatRequest, LLMError
from .parts import (KINDS_OF_FOLDER, LIST, MODEL_SETTINGS, OWN_ONLY, BadList, Places, by_id, checked, differences, file_of, files_in, files_of, folder_size, forge_python, found_in, long,
                    model_of, needs, ollama_app, on_this_pc, ordered, pick_file)
from .power import own_page
from .storage import remote
from .store import Invalid
from .worlds import ready_made

log = logging.getLogger("storyteller.install")

DRIVER = (551, 61)  # what Ollama asks for
SPARE = 2 * 10**9
PACKAGES = 12 * 10**9  # what Forge Neo's Python packages may take, with room for unpacking. Not measured.
PROMPT = Path(__file__).parent / "update-prompt.md"


class Wanted(BaseModel):
    ids: list[str] = Field(max_length=300)
    read: list[str] = Field([], max_length=300)  # notices the player has ticked


class One(BaseModel):
    id: str = Field(max_length=300)


class Where(BaseModel):
    path: str = Field(max_length=1000)


class Copies(BaseModel):
    path: str = Field(max_length=1000)
    picked: list[str] = Field(max_length=500)
    read: list[str] = Field([], max_length=300)


class Pasted(BaseModel):
    text: str = Field(max_length=2_000_000)
    accepted: list[str] = Field([], max_length=300)


class Pack(BaseModel):
    stories: bool = False


def graphics() -> dict | None:
    """Name, memory and driver of the card. Only asks, loads nothing."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
        cards = [[x.strip() for x in line.split(",")] for line in out.stdout.splitlines() if line.count(",") == 2] if out.returncode == 0 else []
        name, memory, driver = max(cards, key=lambda c: int(c[1]))
        numbers = tuple(int(x) for x in driver.split("."))
        return {"name": name, "gb": round(int(memory) / 1024), "driver": driver, "old_driver": numbers < DRIVER}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def ram_gb() -> int:
    if os.name != "nt":
        return 0

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), *((n, ctypes.c_ulonglong) for n in ("total", "free", "a", "b", "c", "d", "e"))]
    status = Status(length=ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return round(status.total / 1024**3)


def runtime_missing() -> bool:
    """The Visual C++ files that ComfyUI and PyTorch may ask for."""
    return os.name == "nt" and not (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "vcruntime140_1.dll").is_file()


class Installer:
    def __init__(self, config: Config, store, roles, llm, generator, queue, videos, ollama: own_ollama.OwnOllama, transport: httpx.BaseTransport | None = None):
        self.places = Places(config.db_path.parent, config.work)
        self.config, self.store, self.roles, self.llm, self.generator, self.queue, self.videos, self.ollama = config, store, roles, llm, generator, queue, videos, ollama
        self.transport = transport
        self.jobs: dict[str, dict] = {}  # what became of each, until the app is closed
        self.work: Work | None = None
        self.current = ""
        self.testing = ""
        self.packing = False
        self._cancelled = False
        self._task: asyncio.Task | None = None
        self._found: dict[str, str] | None = None
        self._models: list[str] = []
        self._card: dict | None = None
        self._looked = 0.0
        self._looking = asyncio.Lock()

    # --- what is there ---

    @property
    def active(self) -> bool:
        return bool(self._task and not self._task.done())

    def parts(self) -> dict[str, dict]:
        return by_id(self.places.current())

    def installed(self) -> dict[str, dict]:
        """Only what is still there. The folder may have been changed by hand."""
        out = {}
        for id_, record in self.places.read()["installed"].items():
            try:
                if record["path"].startswith("ollama:"):
                    if self._found is None or record["path"][7:].lower() in {m.lower() for m in self._models}:
                        out[id_] = record
                elif os.path.exists(long(self.places.at(record["path"]))):
                    out[id_] = record
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
        # start.bat puts it there before there is a list
        if "python" not in out and (self.places.root / "tools" / "python" / "python.exe").is_file():
            out["python"] = {"version": self.parts()["python"]["version"], "path": "tools/python", "hash": "list", "test": "ok"}
        return out

    async def look(self, again: bool = False) -> None:
        now = asyncio.get_running_loop().time()
        if self._found is not None and not again and now - self._looked < 60:
            return
        async with self._looking:
            try:
                models, up = [m.name for m in await self.llm.list_models()], True
            except LLMError:
                models, up = [], False
            if self._card is None:
                self._card = await asyncio.to_thread(graphics) or {}
            self._models = models
            self._found = await asyncio.to_thread(on_this_pc, self.parts(), self.places, self.roles.values(), models, up and not self.ollama.used)
            self._looked = asyncio.get_running_loop().time()

    def state(self, part: dict, here: dict[str, dict]) -> str:
        if record := here.get(part["id"]):
            return "installed" if record["version"] == part["version"] else "update"
        return "found" if part["id"] in (self._found or {}) and part["id"] not in OWN_ONLY else "missing"  # of these the app needs its own

    def too_big(self, part: dict) -> str:
        """Why a model wouldn't run well on this PC, or nothing."""
        needed, card, ram = part.get("min_vram_gb"), (self._card or {}).get("gb", 0), ram_gb()
        if not needed:
            return ""
        if not card:
            return f"Too big for this PC: it has no NVIDIA graphics card that the app can see, and this was made for one with {needed:g} GB of memory."
        if card < needed:
            return f"Too big for this PC: its graphics card has {card} GB of memory. This was only tried with {needed:g} GB, so expect it to be very slow or to fail."
        if part["kind"] == "ollama" and ram and part["bytes"] / 1024**3 + 8 > card + ram:  # Windows and the app need room too
            return f"Too big for this PC: it has {ram} GB of memory and {card} GB on the graphics card."
        return ""

    def ticked(self, parts: list[dict]) -> set[str]:
        """What is recommended for this PC: the list's choice, or the largest storyteller that fits where that one is too big."""
        out = {p["id"] for p in parts if p["default"] and not self.too_big(p)}
        tells = [p for p in parts if p["group"] == "story" and "models.narrator" in p.get("sets", {})]
        if any(p["default"] for p in tells) and not any(p["id"] in out for p in tells):
            if fits := [p for p in tells if not self.too_big(p)]:
                out.add(max(fits, key=lambda p: p.get("min_vram_gb", 0))["id"])
        return out

    async def view(self) -> dict:
        await self.look()
        notes, listed, here = self.places.read(), self.places.current(), self.installed()
        waiting = [item["id"] for item in notes["queue"]]
        rows, ticked = [], self.ticked(listed["components"])
        for part in listed["components"]:
            id_, record = part["id"], here.get(part["id"], {})
            rows.append({
                **{k: part.get(k) for k in ("id", "name", "group", "kind", "version", "bytes", "license", "page", "note", "notice", "default", "min_vram_gb")},
                "default": id_ in ticked,
                **({"default": False, "note": "Not needed: this copy of the app brings the finished interface."} if id_ == "node" and not (ROOT / "frontend" / "src").is_dir() else {}),
                "too_big": self.too_big(part), "needs": self._missing_needs(part, here), "state": self.state(part, here), "where": (self._found or {}).get(id_, ""), "job": self._job(id_, waiting),
                "installed": record.get("version", ""), "checked_by": record.get("hash", ""), "test": record.get("test"), "old": (record.get("old") or {}).get("version", ""), "offer": record.get("offer") or {},
                "removable": bool(record) and id_ in notes["installed"] and self._own(record),
            })
        for id_ in here.keys() - {r["id"] for r in rows}:  # a newer list may not have it any more, but it still takes room
            r = here[id_]
            rows.append({"id": id_, "name": r.get("name", id_), "group": r.get("group", "base"), "kind": "file", "version": r["version"], "bytes": r.get("bytes", 0), "note": "No longer in the list.",
                         "needs": [], "state": "installed", "where": "", "job": None, "installed": r["version"], "checked_by": r.get("hash", ""), "test": r.get("test"),
                         "old": (r.get("old") or {}).get("version", ""), "offer": {}, "removable": self._own(r)})
        drive = shutil.disk_usage(package.nearest(self.places.root))
        more = [{"id": i, "job": self._job(i, waiting)} for i in dict.fromkeys([*waiting, *self.jobs]) if i.startswith("copy:")]
        return {
            "folder": str(self.places.root), "free": drive.free, "card": self._card or None, "runtime_missing": runtime_missing(), "parts": rows, "copies": more,
            "running": self.active, "paused": notes["paused"] and bool(waiting), "testing": self.testing, "packing": self.packing,
            "list": {"made": listed["made"], "own": listed["own"], "older": listed["older"], "newer_own": not listed["own"] and LIST["made"] > listed["made"]},
            "ollama": {"own": self.ollama.used, "problem": self.ollama.problem},
        }

    @staticmethod
    def _own(record: dict) -> bool:
        """A model in the Ollama of this PC may be used by other programs too, so the app leaves it there."""
        return not record["path"].startswith("ollama:") or bool(record.get("own"))

    def _job(self, id_: str, waiting: list[str]) -> dict | None:
        if id_ == self.current and self.work:
            return self.work.view()
        if id_ in waiting:
            return {"state": "waiting"}
        return self.jobs.get(id_)

    def _missing_needs(self, part: dict, here: dict[str, dict]) -> list[str]:
        return [n for n in needs(part) if n not in here and (n in OWN_ONLY or n not in (self._found or {}))]

    # --- asking for something ---

    def _plan(self, ids: list[str]) -> list[str]:
        """These and what they need, without what is here."""
        parts, here = self.parts(), self.installed()
        if unknown := [i for i in ids if i not in parts]:
            raise Invalid(f"{unknown[0]} isn't in the list any more. Load the page again.")
        out = []

        def add(id_: str) -> None:
            state = self.state(parts[id_], here)
            if id_ in out or state == "installed" or state == "found" and id_ not in OWN_ONLY or state == "update" and id_ not in ids:
                return
            for n in self._missing_needs(parts[id_], here):
                add(n)
            out.append(id_)
        for id_ in ordered(parts, ids):
            if id_ in ids:
                add(id_)
        return out

    def room(self, ids: list[str]) -> int:
        """Bytes these take at most while they are installed: the download, and what comes out of it."""
        parts = self.parts()
        total = biggest = 0
        for part in (parts[i] for i in ids):
            packed = part["kind"] not in ("file", "ollama")
            total += part["bytes"] * (4 if packed else 2 if part.get("files") else 1) + (PACKAGES if part.get("after") else 0)
            biggest = max(biggest, part["bytes"] if packed else 0)
        return total + biggest

    async def plan(self, wanted: Wanted) -> dict:
        await self.look()
        ids, parts = self._plan(wanted.ids), self.parts()
        room = self.room(ids)
        free = shutil.disk_usage(package.nearest(self.places.root)).free
        notices: dict[str, list[str]] = {}
        for i in ids:
            if text := parts[i].get("notice"):
                notices.setdefault(text, []).append(i)
        return {"ids": ids, "download": sum(parts[i]["bytes"] for i in ids), "room": room, "free": free,
                "why": f"There isn't enough room: about {room / 1e9:.0f} GB are needed and {free / 1e9:.0f} GB are free." if free < room + SPARE else "",
                "notices": [{"text": t, "ids": i, "page": parts[i[0]].get("page")} for t, i in notices.items()]}

    async def install(self, wanted: Wanted) -> None:
        plan = await self.plan(wanted)
        if plan["why"]:
            raise Invalid(plan["why"])
        self._read(plan["ids"], wanted.read)
        parts = self.parts()
        self._add([{"id": i} for i in sorted(plan["ids"], key=lambda i: parts[i]["group"] != "story")])  # so that one can play while pictures still load

    def _read(self, ids: list[str], read: list[str]) -> None:
        parts = self.parts()
        if unread := [i for i in ids if parts[i].get("notice") and i not in read]:
            raise Invalid(f"Read the note about {parts[unread[0]]['name']} first, and tick that you have.")

    def _add(self, items: list[dict]) -> None:
        self._may_begin()
        notes = self.places.read()
        there = {i["id"] for i in notes["queue"]}
        notes["queue"] += [i for i in items if i["id"] not in there]
        notes["paused"] = False
        self.places.write(notes)
        for item in items:
            self.jobs.pop(item["id"], None)
        self.go()

    def _may_begin(self) -> None:
        if self.packing:
            raise Invalid("The package is still being made.")

    def _idle_or_refuse(self) -> None:
        if self.active:
            raise Invalid("Something is being installed. Pause that first.")
        self._may_begin()
        if self.generator.running or self.queue.making():
            raise Invalid("The app is making something. Wait until that is done.")

    def go(self) -> None:
        if not self.active and self.places.read()["queue"]:
            self._task = asyncio.create_task(self._run())

    async def start(self) -> None:
        """With the app: what was being installed when it was closed goes on. The very first time, the ready-made worlds come in."""
        if self.config.worlds.is_dir() and not (notes := self.places.read()).get("worlds"):
            await asyncio.to_thread(ready_made, self.store, self.config.worlds)
            self.places.write({**notes, "worlds": True})  # who deletes them all doesn't get them again
        if not self.places.read()["paused"]:
            self.go()

    async def pause(self) -> None:
        notes = self.places.read()
        notes["paused"] = True
        self.places.write(notes)
        await self._halt()

    async def _halt(self) -> None:
        if self.work:
            self.work.stop.set()
        if self._task:
            await asyncio.wait({self._task})

    async def close(self) -> None:
        await self._halt()

    async def let_go(self) -> None:
        """Ends the app's own programs, so that their folders can be moved."""
        await self.queue.host.shut_down()
        await self.videos.host.shut_down()
        await self.ollama.stop()

    async def cancel(self, id_: str) -> None:
        notes = self.places.read()
        running = self.active and not notes["paused"]
        if id_ == self.current:
            await self._halt()
            notes = self.places.read()
        notes["queue"] = [i for i in notes["queue"] if i["id"] != id_]
        self.places.write(notes)
        if part := self.parts().get(id_):
            for file in files_of(part) or [part]:
                fetch.remove(fetch.part_file(self.places, file))
        if running:
            self.go()

    # --- doing it ---

    async def _run(self) -> None:
        try:
            while True:
                notes = self.places.read()
                if notes["paused"] or not notes["queue"]:
                    break
                item = notes["queue"][0]
                self.current, self.work = item["id"], Work()
                try:
                    await self._one(item, self.work)
                    self.jobs.pop(item["id"], None)
                except Stopped:
                    return
                except Exception as exc:
                    if not isinstance(exc, (Failed, OSError, LLMError, ImageError)):
                        log.exception("Installing %s failed", item["id"])
                    self.jobs[item["id"]] = {"state": "error", "error": told(exc), "by_hand": isinstance(exc, Refused)}
                notes = self.places.read()
                notes["queue"] = [i for i in notes["queue"] if i["id"] != item["id"]]
                self.places.write(notes)
                await self.look(again=True)
                left = [self.parts().get(i["id"], {}).get("group") for i in notes["queue"]]
                if left and "story" not in left and self.parts().get(item["id"], {}).get("group") == "story":
                    self.current, self.work = "", Work()
                    await self.test("story")
            self.current, self.work = "", Work()  # so that a pause also ends the tests
            groups = {self.parts().get(i, {}).get("group") for i, r in self.installed().items() if r.get("test") is None}
            for group in ("story", "pictures", "videos"):
                if group in groups:
                    await self.test(group)
        except Stopped:
            pass
        finally:
            self.current, self.work, self.testing = "", None, ""

    async def _wait_for_quiet(self, work: Work) -> None:
        """What takes the disk, the processor or the graphics card doesn't run beside a reply, a picture or a video."""
        while self.generator.running or self.queue.making():
            work.detail = "Waiting until the app has finished what it is making."
            work.step()
            await asyncio.sleep(0.3)
        work.detail = ""

    async def _one(self, item: dict, work: Work) -> None:
        if item["id"].startswith("copy:"):
            return await asyncio.to_thread(self._copy, Path(item["from"]), self.places.at(item["to"]), work)
        part = self.parts().get(item["id"])
        if not part:
            raise Failed("This isn't in the list any more")
        await self.look()
        if missing := self._missing_needs(part, self.installed()):
            raise Failed(f"{self.parts()[missing[0]]['name']} is missing, which this needs")
        if part["kind"] == "ollama":
            return await self._pull(part, work, item.get("from"))
        file = fetch.part_file(self.places, part)

        def get() -> tuple[str, str]:
            if given := item.get("from"):
                self._copy(Path(given), file, work)
                return fetch.verify(None, part, file, work)
            with self._client() as client:
                fetch.download(client, part, file, work)
                return fetch.verify(client, part, file, work)
        try:
            sha, by = await asyncio.to_thread(get)
            await self._wait_for_quiet(work)
            target = self.places.target(part)
            new = file if part["kind"] == "file" else await asyncio.to_thread(self._unpacked, part, file, target, work)
            await self._wait_for_quiet(work)
            await self._let_go_of(part)
            before = self.places.read()["installed"].get(part["id"])
            old = await asyncio.to_thread(self._place, new, target, before)
        finally:
            if part["kind"] != "file":
                await asyncio.to_thread(fetch.remove, self._new(self.places.target(part)))
        if part["kind"] != "file":
            fetch.remove(file)
        self._note(part, {"path": self.places.note(target), "sha256": sha, "hash": by, "old": old})
        if part["id"] == "ollama":
            await self.ollama.settle()

    def _client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport, timeout=httpx.Timeout(60, connect=20), follow_redirects=False)

    @staticmethod
    def _new(target: Path) -> Path:
        return target.with_name(target.name + ".new")

    def _unpacked(self, part: dict, file: Path, target: Path, work: Work) -> Path:
        into = self._new(target)
        fetch.unpack(part["kind"], file, into, work, self.places.root / "tools" / "7zip" / "7zr.exe")
        root = fetch.only_folder(into)
        if not os.path.exists(long(root / part["check"])):
            raise Failed(f"The archive doesn't hold {part['check']}, so it isn't what the app expects")
        if part.get("after") == "forge-packages":
            fetch.forge_packages(root, self.places.root / "tools", work)
        return root

    def _place(self, new: Path, target: Path, before: dict | None) -> dict | None:
        """The version before stays beside the new one, under another name, so that no program picks it by itself."""
        previous = None
        if before and not before["path"].startswith("ollama:"):
            try:
                previous = self.places.at(before["path"])
            except ValueError:
                pass
            if previous and previous != target and os.path.exists(long(previous)):
                fetch.remove(aside(previous))
                fetch.rename(previous, aside(previous))
                try:
                    fetch.place(new, target)
                except OSError:
                    fetch.rename(aside(previous), previous)
                    raise
                return {k: before.get(k) for k in ("version", "path", "sha256", "hash")}
        there = fetch.place(new, target)
        return {k: before.get(k) for k in ("version", "path", "sha256", "hash")} if there and before else None

    async def _let_go_of(self, part: dict) -> None:
        """Windows can't replace the files of a program that runs."""
        if part["id"] == "ollama":
            await self.ollama.stop()
        elif part["group"] == "pictures" and part["kind"] != "file":
            await self.queue.host.shut_down()
        elif part["id"] == "comfyui":
            await self.videos.host.shut_down()

    def _note(self, part: dict, record: dict) -> None:
        notes = self.places.read()
        notes["installed"][part["id"]] = {"name": part["name"], "group": part["group"], "version": part["version"], "bytes": part["bytes"], "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                                          "test": None if part["group"] != "base" else "ok", **record}
        self.places.write(notes)

    async def _pull(self, part: dict, work: Work, given: str | None) -> None:
        name = model_of(part)
        await self.ollama.settle()
        own = self.ollama.used
        if given:
            if not own:
                raise Failed("The app uses the Ollama of this PC, and doesn't put files into its folder")
            await asyncio.to_thread(self._copy_model, Path(given), name, work)
        elif part.get("files"):
            await self._build(part, name, work)
        else:
            for wait in (*fetch.WAITS, None):
                work.begin("downloading", part["bytes"], work.done)
                layers: dict[str, int] = {}
                try:
                    async for said in self.llm.pull(name):
                        if digest := said.get("digest"):
                            layers[digest] = said.get("completed") or 0
                            work.step(sum(layers.values()) - work.done)
                        else:
                            work.detail = str(said.get("status") or "")[:120]
                            work.step()
                    break
                except (LLMError, httpx.TransportError) as exc:
                    if wait is None or "not found" in str(exc) or "does not exist" in str(exc):
                        raise Failed(str(exc).rstrip(".")) from exc
                    work.detail = "The connection broke. Trying again soon."
                    for _ in range(int(wait * 5) + 1):
                        work.step()
                        await asyncio.sleep(0.2)
        if name.lower() not in {m.name.lower() for m in await self.llm.list_models()}:
            raise Failed(f"Ollama doesn't list {name} after the download")
        before = self.places.read()["installed"].get(part["id"])
        old = {k: before.get(k) for k in ("version", "path")} if before and before["path"].lower() != part["url"].lower() else None
        self._note(part, {"path": part["url"], "hash": "ollama", "own": own, "old": old})

    async def _build(self, part: dict, name: str, work: Work) -> None:
        """For a model that Ollama can't get by itself, because it is in several files. They stay until the model is there, so a break costs no new download."""
        files = files_of(part)

        def get() -> list[str]:
            with self._client() as client:
                out = []
                for file in files:
                    fetch.download(client, file, fetch.part_file(self.places, file), work)
                    out.append(fetch.verify(client, file, fetch.part_file(self.places, file), work)[0])
                return out
        sums = await asyncio.to_thread(get)
        await self._wait_for_quiet(work)
        work.begin("copying", part["bytes"])
        for file, sha in zip(files, sums):
            await self.llm.add_file(long(fetch.part_file(self.places, file)), sha, work.step)
        work.begin("building")
        build = part.get("build", {})
        more = {**build, "license": part.get("license", ""), **({"template": "{{ .Prompt }}"} if build.get("renderer") else {})}  # a renderer writes the whole prompt
        async for said in self.llm.create(name, {file_of(f): s for f, s in zip(files, sums)}, more):
            work.detail = str(said.get("status") or "")[:120]
            work.step()
        for file in files:
            fetch.remove(fetch.part_file(self.places, file))

    # --- copying from another folder or drive ---

    def _copy(self, source: Path, target: Path, work: Work) -> None:
        if os.path.exists(long(target)) and target.suffix != ".part":
            raise Failed(f"There is a file {target.name} already")
        size = source.stat().st_size
        os.makedirs(long(target.parent), exist_ok=True)
        half = target if target.suffix == ".part" else target.with_name(target.name + ".part")
        work.begin("copying", size)
        try:
            with open(source, "rb") as a, open(long(half), "wb") as b:
                while block := a.read(fetch.BLOCK):
                    work.step(len(block))
                    b.write(block)
        except BaseException:
            fetch.remove(half)
            raise
        if half.stat().st_size != size:
            fetch.remove(half)
            raise Failed("The copy isn't as long as the original")
        if half != target:
            fetch.rename(half, target)

    def _manifest(self, folder: Path, name: str) -> Path:
        name, tag = name.rsplit(":", 1)
        if name.startswith("hf.co/"):
            return folder / "manifests" / name / tag
        return folder / "manifests" / "registry.ollama.ai" / (name if "/" in name else f"library/{name}") / tag

    def _copy_model(self, folder: Path, name: str, work: Work) -> None:
        """A model of Ollama is a note and the files it names, which are called after their checksums."""
        import json
        import re
        note, own = self._manifest(folder, name), self.places.root / "models" / "ollama"
        said = json.loads(note.read_text(encoding="utf-8"))
        layers = [x for x in (said["config"], *said["layers"])]
        work.begin("copying", sum(x["size"] for x in layers))
        for layer in layers:
            digest = layer["digest"]
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise Failed("That model of Ollama is damaged")
            file = "sha256-" + digest[7:]
            target = own / "blobs" / file
            if target.is_file() and target.stat().st_size == layer["size"]:
                work.step(layer["size"])
                continue
            os.makedirs(target.parent, exist_ok=True)
            h, half = fetch.hashlib.sha256(), target.with_name(file + ".part")
            try:
                with open(folder / "blobs" / file, "rb") as a, open(half, "wb") as b:
                    while block := a.read(fetch.BLOCK):
                        work.step(len(block))
                        h.update(block)
                        b.write(block)
                if h.hexdigest() != digest[7:]:
                    raise Failed("That model of Ollama is damaged")
                os.replace(half, target)
            except BaseException:
                fetch.remove(half)
                raise
        target = self._manifest(own, name)
        os.makedirs(target.parent, exist_ok=True)
        shutil.copyfile(note, target)

    def _source(self, text: str) -> Path:
        path = Path(os.path.expandvars(text.strip().strip('"').strip()))
        if not path.is_absolute() or not path.exists():
            raise Invalid("That folder or file isn't there. Write its whole path, such as E:\\Models.")
        if remote(path):
            raise Invalid("That is a network drive. Copy the files to a drive of this PC first.")
        return path

    def scan(self, text: str) -> dict:
        """What of the list, and which other models, are in a folder or are this file. Changes nothing."""
        path = self._source(text)
        if path.resolve().is_relative_to(self.places.root / "models") or path.resolve() == self.places.root:
            raise Invalid("That is the folder of the app itself.")
        parts, here = self.parts(), self.installed()
        found, taken = [], set()
        files = [(path, path.stat().st_size)] if path.is_file() else files_in([path], (".safetensors", ".zip", ".7z", ".gz", ".exe"), 60)
        for id_, part in parts.items():
            if part["kind"] == "ollama":
                stores = [p for p in (path, path / "ollama", path / "models", path / "models" / "ollama", path / "Ollama") if path.is_dir() and self._manifest(p, model_of(part)).is_file()]
                if stores and self.ollama.used:
                    found.append({"id": id_, "name": part["name"], "path": str(stores[0]), "bytes": part["bytes"], "state": self.state(part, here), "notice": part.get("notice")})
                continue
            if hit := pick_file(part, files):
                taken.add(hit[0])
                found.append({"id": id_, "name": part["name"], "path": str(hit[0]), "bytes": hit[1], "state": self.state(part, here), "notice": part.get("notice")})
        others = []
        for file, size in files:
            kind = next((KINDS_OF_FOLDER[p.lower()] for p in reversed(file.parts[:-1]) if p.lower() in KINDS_OF_FOLDER), None)
            if file in taken or not kind or file.suffix.lower() != ".safetensors":
                continue
            to = f"models/{kind}/{file.name}"
            if not (self.places.root / to).exists():
                others.append({"id": f"copy:{to}", "name": file.name, "folder": kind, "path": str(file), "bytes": size})
        return {"path": str(path), "found": found, "others": others[:400]}

    async def copy(self, body: Copies) -> None:
        said = await asyncio.to_thread(self.scan, body.path)
        rows = {r["id"]: r for r in [*said["found"], *said["others"]]}
        picked = [rows[i] for i in dict.fromkeys(body.picked) if i in rows]
        if not picked:
            raise Invalid("Nothing of that is there any more. Look again.")
        self._read([r["id"] for r in picked if not r["id"].startswith("copy:")], body.read)
        size, free = sum(r["bytes"] for r in picked), shutil.disk_usage(package.nearest(self.places.root)).free
        if free < size + SPARE:
            raise Invalid(f"There isn't enough room: {size / 1e9:.0f} GB are needed and {free / 1e9:.0f} GB are free.")
        self._add([{"id": r["id"], "from": r["path"], **({"to": r["id"][5:]} if r["id"].startswith("copy:") else {})} for r in picked])

    # --- the test, and the settings ---

    async def test(self, group: str) -> None:
        """Only what really works counts as installed."""
        work, here, parts = self.work or Work(), self.installed(), self.parts()
        mine = [i for i, p in parts.items() if i in here and p["group"] == group]  # in the order of the list: the recommended one comes first
        self.testing = group
        try:
            await self._wait_for_quiet(work)
            sets = {k: v for i in mine for k, v in parts[i].get("sets", {}).items()}
            values = self.roles.values().but({k: v for k, v in sets.items() if self._should(k, v)})
            why = await {"story": self._try_story, "pictures": self._try_picture, "videos": self._try_videos}[group](values, here, work)
        except (LLMError, ImageError, OSError) as exc:
            why = told(exc)
        finally:
            self.testing = ""
        notes = self.places.read()
        for id_ in mine:
            if id_ not in notes["installed"]:
                continue
            record = notes["installed"][id_]
            first, record["test"] = record["test"] != "ok", why or "ok"
            if why is None:
                record["test"] = None  # nothing to try yet, such as Forge without a model
                continue
            if why:
                continue
            record["offer"] = {}
            for key, value in parts[id_].get("sets", {}).items():
                if key == "models.helper" and not first and not self.roles.values()[key]:
                    continue  # the player went back to one model for both
                if self._should(key, value):
                    self.store.change_settings({key: value})
                elif self.roles.values()[key] != value:
                    record["offer"][key] = value
        self.places.write(notes)

    def _should(self, key: str, value: str) -> bool:
        """Only a setting that is empty or points to something that isn't there is changed without asking."""
        now = self.roles.values()[key]
        if not now or now == value:
            return True
        if key in MODEL_SETTINGS:
            return now.lower() not in {m.lower() for m in self._models}
        folder = Path(self.places.fill(now))
        return not (forge_python(folder) and (folder / "launch.py").is_file() if key == "images.forge_folder" else (folder / "ComfyUI" / "main.py").is_file())

    async def _try_story(self, values, here: dict, work: Work) -> str | None:
        """Each model that tells or helps says a word."""
        names = [here[i]["path"][7:] for i, p in self.parts().items() if i in here and here[i]["path"].startswith("ollama:") and any(k in p.get("sets", {}) for k in MODEL_SETTINGS)]
        for name in names:
            if why := await self._speaks(name, work):
                return why
        return "" if names else None

    async def _speaks(self, name: str, work: Work) -> str:
        text = ""
        async for chunk in self.llm.chat(ChatRequest(model=name, messages=[{"role": "user", "content": "Say in one short sentence that you are ready."}], max_tokens=60, options={"num_ctx": 4096}, purpose="installtest")):
            text += "" if chunk.thinking else chunk.text
            work.step()
        return "" if text.strip() else f"The model {name} answered with nothing."

    async def _try_picture(self, values, here: dict, work: Work) -> str | None:
        if not any(p["group"] == "pictures" and p["folder"] == "models/diffusion_models" and (i in here or i in (self._found or {})) for i, p in self.parts().items()):
            return None
        host, card = self.queue.host, self.llm.card
        self.queue.reserved = True
        try:
            maker = await host.ready(values, work.stop.is_set)
            if values["images.mode"] != "cpu":
                card.take()
                await card.quiet()
                await self.llm.unload_all()
            catalog = await maker.catalog()
            names = [file_of(self.parts()[i]) for i in here if self.parts().get(i, {}).get("folder") == "models/diffusion_models"]
            checkpoint = next((c for c in catalog["checkpoints"] for n in names if Path(c.replace("\\", "/")).name.startswith(Path(n).stem)), None) or images.auto_checkpoint(catalog["checkpoints"], values["images.mode"])
            if not checkpoint:
                return "Forge Neo runs, but doesn't list a picture model."
            family = images.family_of(checkpoint)
            drawing = asyncio.create_task(maker.draw({
                "prompt": "a small stone cottage on a hill, morning light", "negative": "", "width": 512, "height": 512, "steps": min(family.steps, 4), "cfg": family.cfg,
                "sampler": family.sampler, "scheduler": family.scheduler, "checkpoint": checkpoint, "modules": images.auto_modules(family, catalog["modules"])}))
            while not drawing.done():
                await asyncio.wait({drawing}, timeout=0.5)
                if work.stop.is_set():
                    await maker.interrupt()
                    drawing.cancel()
                    raise Stopped
            drawing.result()
            return ""
        except images.Stopped as exc:
            raise Stopped from exc
        finally:
            await host.shut_down()  # the next picture starts it again
            card.give_back()
            self.queue.reserved = False
            self.queue.wake()

    async def _try_videos(self, values, here: dict, work: Work) -> str | None:
        host = self.videos.host
        try:
            maker = await host.ready(values, work.stop.is_set)
            catalog = await maker.catalog()
        except images.Stopped as exc:
            raise Stopped from exc
        finally:
            await host.shut_down()
        models = [i for i in here if self.parts().get(i, {}).get("group") == "videos" and self.parts()[i]["folder"] == "models/diffusion_models"]
        if models and not catalog["models"]:
            return "ComfyUI runs, but doesn't list the H3 files."
        return "" if catalog["models"] else None

    async def try_again(self, group: str) -> None:
        self._idle_or_refuse()

        async def run() -> None:
            self.work = Work()
            try:
                await self.look(again=True)
                await self.test(group)
            except Stopped:
                pass
            finally:
                self.work = None
        self._task = asyncio.create_task(run())

    def accept(self, id_: str) -> None:
        """The player wants the new model or folder in the settings after all."""
        notes = self.places.read()
        record = notes["installed"].get(id_) or {}
        if offer := record.get("offer"):
            self.store.change_settings(offer)
            record["offer"] = {}
            self.places.write(notes)

    # --- back and away ---

    async def go_back(self, id_: str) -> None:
        self._idle_or_refuse()
        notes = self.places.read()
        record, part = notes["installed"].get(id_), self.parts().get(id_) or {"id": id_, "group": "", "kind": "file"}
        old = (record or {}).get("old")
        if not old:
            raise Invalid("There is no version before this one.")
        if not record["path"].startswith("ollama:"):
            await self._let_go_of(part)
            now, before = self.places.at(record["path"]), self.places.at(old["path"])
            if not os.path.exists(long(aside(before))):
                raise Invalid("The version before isn't there any more.")

            def turn() -> None:
                if now == before:
                    return fetch.swap(now)
                fetch.remove(aside(now))
                fetch.rename(now, aside(now))
                fetch.rename(aside(before), before)
            await asyncio.to_thread(turn)
        else:
            for key in MODEL_SETTINGS:
                if self.roles.values()[key] == record["path"][7:]:
                    self.store.change_settings({key: old["path"][7:]})
        notes["installed"][id_] = {**record, **old, "test": "ok", "offer": {}, "old": {k: record.get(k) for k in ("version", "path", "sha256", "hash")}}
        self.places.write(notes)
        await self.ollama.settle()
        await self.look(again=True)

    async def remove(self, id_: str, only_old: bool = False) -> None:
        """Only what the app installed itself, and only in its own folders."""
        self._idle_or_refuse()
        notes = self.places.read()
        record = notes["installed"].get(id_)
        if not record:
            raise Invalid("The app didn't install that, so it doesn't remove it.")
        if not self._own(record):
            raise Invalid("That model is in the Ollama of this PC. Remove it there if nothing else needs it.")
        old, part = record.get("old"), self.parts().get(id_) or {"id": id_, "group": "", "kind": "file"}
        for entry, spare in ((old, True), *(() if only_old else ((record, False),))):
            if not entry:
                continue
            if entry["path"].startswith("ollama:"):
                if record.get("own") and self.ollama.used:
                    await self.llm.delete(entry["path"][7:])
                continue
            path = self.places.at(entry["path"])
            if not spare:
                await self._let_go_of(part)
            await asyncio.to_thread(fetch.remove, aside(path) if spare else path)
        if only_old:
            record["old"] = None
        else:
            del notes["installed"][id_]
        self.places.write(notes)
        self.jobs.pop(id_, None)
        await self.ollama.settle()
        await self.look(again=True)

    # --- a new list ---

    def prompt(self) -> str:
        import json
        card, listed = self._card or {}, self.places.current()
        text = PROMPT.read_text(encoding="utf-8")
        for name, value in {
            "graphics card": card.get("name") or "not known", "graphics memory": str(card.get("gb") or "an unknown number of"), "RAM": str(ram_gb() or "an unknown number of"),
            "free space": f"{shutil.disk_usage(package.nearest(self.places.root)).free / 1e9:.0f}", "Windows version": f"Windows {platform.release()} ({platform.version()})",
            "date": datetime.now().strftime("%d %B %Y"),
        }.items():
            text = text.replace("{" + name + "}", value)
        return text.replace("{current list}", json.dumps({k: listed[k] for k in ("format", "made", "components")}, ensure_ascii=False, indent=1))

    def compare(self, text: str) -> tuple[dict, list[dict]]:
        try:
            new = checked(found_in(text))
        except BadList as exc:
            raise Invalid(str(exc)) from exc
        return new, differences(self.places.current(), new)

    async def use_list(self, body: Pasted) -> None:
        self._no_queue()
        new, changes = self.compare(body.text)
        if left := [c for c in changes if c["strange"] and c["id"] not in body.accepted]:
            raise Invalid(f"Tick the source of {(left[0]['new'] or {}).get('name', left[0]['id'])} first, or leave the old list.")
        self.places.use(new, [c["id"] for c in changes if c["strange"]])
        await self.look(again=True)

    async def last_list(self) -> None:
        self._no_queue()
        self.places.back()
        await self.look(again=True)

    def _no_queue(self) -> None:
        if self.active or self.places.read()["queue"]:
            raise Invalid("Something is still being installed. Wait until that is done, or cancel it.")

    # --- the first start ---

    async def first(self) -> bool:
        """Is this a computer where nothing is set up yet?"""
        if self.places.read()["dismissed"] or self.ollama.program() or await asyncio.to_thread(ollama_app):
            return False
        try:
            return not await self.llm.list_models()
        except LLMError:
            return True

    def dismiss(self) -> None:
        notes = self.places.read()
        notes["dismissed"] = True
        self.places.write(notes)


def told(exc: BaseException) -> str:
    if isinstance(exc, OSError) and (exc.errno == 28 or getattr(exc, "winerror", None) in (39, 112)):
        return "The drive is full."
    if isinstance(exc, PermissionError):
        return "Windows doesn't let the app write there. A program may still be using the files."
    return (str(exc) or type(exc).__name__).rstrip(".") + "."


def add_installer(app: FastAPI, installer: Installer) -> None:
    app.state.installer = installer

    @app.get("/api/install")
    async def show():
        return await installer.view()

    @app.get("/api/install/first")
    async def first():
        return {"show": await installer.first()}

    @app.get("/api/install/prompt", response_class=PlainTextResponse)
    async def prompt():
        await installer.look()
        return installer.prompt()

    def ours(path: str, model=None):
        """Only the app's own page may ask for anything that changes something."""
        def add(work):
            if model:
                async def route(body: model, request: Request):
                    own_page(request)
                    return await work(body) or await installer.view()
            else:
                async def route(request: Request):
                    own_page(request)
                    return await work() or await installer.view()
            app.post(f"/api/install/{path}")(route)
            return work
        return add

    @ours("look")
    async def look():
        await installer.look(again=True)

    @ours("dismiss")
    async def dismiss():
        installer.dismiss()

    @ours("plan", Wanted)
    async def plan(body):
        return await installer.plan(body)

    @ours("start", Wanted)
    async def start(body):
        await installer.install(body)

    @ours("pause")
    async def pause():
        await installer.pause()

    @ours("continue")
    async def resume():
        installer._add([])

    @ours("cancel", One)
    async def cancel(body):
        await installer.cancel(body.id)

    @ours("test", One)
    async def test(body):
        if body.id not in ("story", "pictures", "videos"):
            raise Invalid("There is nothing to test there.")
        await installer.try_again(body.id)

    @ours("accept", One)
    async def accept(body):
        installer.accept(body.id)

    @ours("back", One)
    async def back(body):
        await installer.go_back(body.id)

    @ours("remove", One)
    async def remove(body):
        await installer.remove(body.id)

    @ours("remove-old", One)
    async def remove_old(body):
        await installer.remove(body.id, only_old=True)

    @ours("size", One)
    async def size(body):
        record = installer.installed().get(body.id) or {}
        path = record.get("path", "ollama:")
        return {"bytes": record.get("bytes", 0) if path.startswith("ollama:") else await asyncio.to_thread(lambda: folder_size(p) if (p := installer.places.at(path)).is_dir() else p.stat().st_size)}

    @ours("scan", Where)
    async def scan(body):
        return await asyncio.to_thread(installer.scan, body.path)

    @ours("copy", Copies)
    async def copy(body):
        await installer.copy(body)

    @ours("compare", Pasted)
    async def compare(body):
        new, changes = installer.compare(body.text)
        return {"made": new["made"], "changes": changes}

    @ours("use-list", Pasted)
    async def use_list(body):
        await installer.use_list(body)

    @ours("last-list")
    async def last_list():
        await installer.last_list()

    @app.get("/api/install/package")
    async def sizes():
        return await asyncio.to_thread(package.sizes, installer.config)

    @app.post("/api/install/package")
    async def pack(body: Pack, request: Request):
        own_page(request)
        installer._idle_or_refuse()
        installer.packing = True
        try:
            made = await asyncio.to_thread(package.make, installer.config, installer.store, body.stories)
        finally:
            installer.packing = False
        return FileResponse(made, filename="StorytellerAI.zip", media_type="application/zip", background=BackgroundTask(made.unlink, missing_ok=True))


