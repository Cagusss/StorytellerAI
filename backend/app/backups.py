"""Copies of all stories, made by themselves once a day, and taking a single story back out of one."""
import asyncio
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

from .store import Invalid, NotFound, Store
from .power import own_page

log = logging.getLogger("storyteller.backups")

DAILY = re.compile(r"stories-daily-(\d{8}-\d{6})\.db")
MINE = re.compile(r"stories-(?:daily|own|v\d+)-(\d{8}-\d{6})\.db")  # all that can be taken back from
OLD, LOOK = 20 * 3600, 600  # seconds: when a new one is due, and how often that is checked
DAYS, WEEKS = 7, 4
KEEP_DELETED = timedelta(days=30)


def when(name: str) -> datetime | None:
    found = MINE.fullmatch(name)
    try:
        return datetime.strptime(found[1], "%Y%m%d-%H%M%S") if found else None
    except ValueError:
        return None


def outdated(names: list[str]) -> list[str]:
    """The daily ones that can go: the newest of each of the last 7 days that have one stays, and of the last 4 weeks."""
    daily = sorted((n for n in names if DAILY.fullmatch(n) and when(n)), key=when, reverse=True)
    keep: set[str] = set()
    for of, most in ((lambda n: when(n).date(), DAYS), (lambda n: when(n).isocalendar()[:2], WEEKS)):
        newest: dict = {}
        for n in daily:
            newest.setdefault(of(n), n)
        keep |= set(list(newest.values())[:most])
    return [n for n in daily if n not in keep]


class Backups:
    def __init__(self, store: Store, quiet, wanted):
        self.store, self.quiet, self.wanted = store, quiet, wanted
        self.folder = store.path.parent / "backups"
        self.error = ""
        self._stop = threading.Event()
        self._one = threading.Lock()
        self._task: asyncio.Task | None = None

    def names(self) -> list[str]:
        return [p.name for p in self.folder.glob("stories-*.db") if when(p.name)]

    def due(self) -> bool:
        done = max((when(n) for n in self.names() if DAILY.fullmatch(n)), default=None)
        changed = datetime.fromtimestamp(self.store.path.stat().st_mtime)
        return not done or (datetime.now() - done).total_seconds() > OLD and changed > done

    def make(self, kind: str = "daily") -> str:
        """Small steps, so that playing goes on meanwhile. It gets its name only once it has been checked."""
        with self._one:
            size = self.store.path.stat().st_size
            if shutil.disk_usage(self.store.path.parent).free < 2 * size + 50_000_000:
                raise Invalid("There isn't enough room on the drive for a backup.")
            self.folder.mkdir(exist_ok=True)
            target = self.folder / f"stories-{kind}-{datetime.now():%Y%m%d-%H%M%S}.db"
            part, ends = target.with_name(target.name + ".part"), time.monotonic() + 600

            def step(*_):
                if self._stop.is_set() or time.monotonic() > ends:
                    raise InterruptedError("It took too long, or the app was closed.")
            try:
                part.unlink(missing_ok=True)
                with closing(sqlite3.connect(self.store.path)) as here, closing(sqlite3.connect(part)) as there:
                    here.backup(there, pages=1000, progress=step, sleep=0.01)
                    if there.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise OSError("The copy can't be read.")
                part.replace(target)
            finally:
                part.unlink(missing_ok=True)
            for name in outdated(self.names()):
                (self.folder / name).unlink(missing_ok=True)
            return target.name

    async def _every_day(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                if self.wanted() and self.quiet() and await asyncio.to_thread(self.due):
                    await asyncio.to_thread(self.make)
                    self.error = ""
            except (OSError, sqlite3.Error, Invalid) as exc:
                log.exception("The daily backup failed")
                self.error = f"The last daily backup didn't work: {exc}"
            await asyncio.sleep(LOOK)

    def start(self) -> None:
        self._task = asyncio.create_task(self._every_day())

    async def close(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.wait({self._task})
        await asyncio.to_thread(lambda: self._one.acquire(timeout=10) and self._one.release())  # one that is being made ends first

    # --- looking into one ---

    def file(self, name: str) -> Path:
        if not when(name) or not (path := self.folder / name).is_file():
            raise NotFound("That backup isn't there any more.")
        return path

    def view(self) -> dict:
        out = []
        for name in sorted(self.names(), key=when, reverse=True):
            path = self.folder / name
            out.append({"name": name, "at": when(name).astimezone().isoformat(), "size": path.stat().st_size, "kind": "daily" if "-daily-" in name else "own" if "-own-" in name else "update"})
        return {"backups": out, "error": self.error}

    def stories(self, name: str) -> list[dict]:
        """Read as it is, whatever version made it."""
        with closing(sqlite3.connect(f"{self.file(name).resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            gone = " WHERE deleted_at IS NULL" if any(r["name"] == "deleted_at" for r in db.execute("PRAGMA table_info(stories)")) else ""
            return [dict(r) for r in db.execute(f"SELECT s.id, s.title, s.updated_at, (SELECT count(*) FROM turns t WHERE t.story_id = s.id AND t.undo_group IS NULL) AS turn_count FROM stories s{gone} ORDER BY s.updated_at DESC")]

    def take(self, name: str, story_id: str, copy_files) -> str:
        """The story as it was then comes back beside the one of today. An older backup is brought up to date as a copy, never itself."""
        path, day = self.file(name), when(name)
        with tempfile.TemporaryDirectory(prefix="storyteller-", ignore_cleanup_errors=True) as folder:
            copy = Path(folder) / "stories.db"
            shutil.copy2(path, copy)
            then = Store(copy)
            title = then.get_story(story_id)["title"]
            new, pictures = self.store.copy_story(story_id, f"{title[:170]} (backup of {day.day} {day:%B})", then=then)
        copy_files(pictures)
        return new


class TakeBody(BaseModel):
    story: str = Field(max_length=64)


def add_backups(app: FastAPI, store: Store, backups: Backups, queue) -> None:
    app.state.backups, backups.queue = backups, queue

    @app.get("/api/backups")
    def show():
        return backups.view()

    @app.post("/api/backups")
    def make(request: Request):
        own_page(request)
        try:
            backups.make("own")
        except (OSError, sqlite3.Error) as exc:
            raise Invalid(f"The backup didn't work: {exc}") from exc
        return backups.view()

    @app.get("/api/backups/{name}")
    def inside(name: str):
        return backups.stories(name)

    @app.post("/api/backups/{name}/take")
    def take(name: str, body: TakeBody, request: Request):
        own_page(request)
        return {"id": backups.take(name, body.story, queue.copy_files)}

    @app.get("/api/deleted")
    def deleted():
        return store.deleted_stories()

    @app.post("/api/deleted/{story_id}/restore")
    def restore(story_id: str, request: Request):
        own_page(request)
        store.restore_story(story_id)
        return {}

    @app.post("/api/deleted/{story_id}/remove")
    async def remove(story_id: str, request: Request):
        own_page(request)
        if all(s["id"] != story_id for s in store.deleted_stories()):
            raise NotFound("That story isn't among the deleted ones any more.")
        queue.forget_story(story_id)
        store.delete_story(story_id)
        return {}


def clear_deleted(store: Store, queue) -> None:
    """Those deleted more than 30 days ago go for good, with their pictures."""
    for s in store.deleted_stories():
        if datetime.fromisoformat(s["deleted_at"]) < datetime.now().astimezone() - KEEP_DELETED:
            queue.forget_story(s["id"])
            store.delete_story(s["id"])
