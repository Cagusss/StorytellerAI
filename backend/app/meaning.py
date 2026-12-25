"""Finds old passages by what they mean, when they share no words with the question. A small model turns texts into numbers, on the processor,
so that the story model keeps the graphics card. Without such a model the word search goes on alone.

The numbers are kept in a file of their own beside the stories. They hold no text and can be made again at any time, so no backup needs them.
"""
import asyncio
import hashlib
import logging
import math
import re
import sqlite3
import time
from array import array
from contextlib import closing
from pathlib import Path

from .llm import LLMError
from .roles import Roles
from .world import World

log = logging.getLogger("storyteller.meaning")

ASK = "Instruct: Given what a player writes in an interactive story, retrieve earlier passages of the story that it refers to\nQuery:"
PIECE = 420  # letters of a passage
BATCH = 8  # passages at once; the player's next action waits for no more than one batch
PATIENCE = 1.5  # seconds a question may take. Then the reply is written without it
AGAIN = 600  # seconds until a model that wasn't there or didn't answer is asked for again
MOST = 400_000  # passages kept
# Does the player ask for something? Plain actions need nothing from long ago.
ASKING = re.compile(r"\?|\b(ask\w*|tell|remember\w*|remind\w*|recall|forg[eo]t\w*|think back|what|who|whom|whose|where|when|why|which|how)\b", re.I)


def pieces(text: str) -> list[str]:
    """Paragraphs; long ones in parts of whole sentences, so that what is found is also what is shown."""
    out = []
    for p in text.splitlines():
        p = " ".join(p.split())
        if len(p) <= 20:
            continue
        part = ""
        for s in re.split(r"(?<=[.!?…\"”])\s+", p):
            if part and len(part) + len(s) + 1 > PIECE:
                out.append(part)
                part = ""
            part = f"{part} {s}".strip()
        out.append(part)
    return out


def _dot(a, b) -> float:
    return math.sumprod(a, b) if hasattr(math, "sumprod") else sum(x * y for x, y in zip(a, b))


class Meaning:
    def __init__(self, roles: Roles):
        self.roles = roles
        self._rest = 0.0  # no model until then
        self._now: str | None = None

    @property
    def path(self) -> Path:
        return Path(self.roles.store.path).with_name("meaning.db")

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID")
        return db

    @staticmethod
    def _key(model: str, text: str) -> str:
        return hashlib.sha1(f"{model}\n{text}".encode()).hexdigest()

    def _saved(self, model: str, texts: list[str]) -> dict[str, bytes]:
        if not self.path.is_file():
            return {}
        by, out = {self._key(model, t): t for t in texts}, {}
        with closing(self._db()) as db:
            keys = list(by)
            for i in range(0, len(keys), 500):
                some = keys[i:i + 500]
                out |= {by[k]: data for k, data in db.execute(f"SELECT key, data FROM vectors WHERE key IN ({','.join('?' * len(some))})", some)}
        return out

    async def model(self) -> str | None:
        """The one from the settings, or the smallest installed."""
        values = self.roles.values()
        if not values["memory.meaning"] or time.monotonic() < self._rest:
            return None
        there = sorted((m for m in await self.roles.client.list_models() if "embedding" in m.capabilities), key=lambda m: m.size)
        found = next((m.name for m in there if m.name == values["models.embedding"]), None) or (there[0].name if there else None)
        if not found:
            self._rest = time.monotonic() + AGAIN
        self._now = found
        return found

    def may(self, story_id: str) -> bool:
        return self.roles.values(story_id)["memory.meaning"] and time.monotonic() >= self._rest

    def missing(self, texts: list[str]) -> bool:
        """Is there anything new to read? Only a guess before a model was found."""
        return bool(texts) and (self._now is None or len(self._saved(self._now, texts)) < len(set(texts)))

    async def learn(self, texts: list[str]) -> None:
        """Reads what is new, newest first, in small steps. Each step is saved, so it can be cut off at any time."""
        try:
            if not (model := await self.model()):
                return
            saved = await asyncio.to_thread(self._saved, model, texts)
            new = [t for t in dict.fromkeys(reversed(texts)) if t not in saved]
            for i in range(0, len(new), BATCH):
                some = new[i:i + BATCH]
                got = await self.roles.client.embed(model, some, 120)
                await asyncio.to_thread(self._save, [(self._key(model, t), array("f", v).tobytes()) for t, v in zip(some, got, strict=True)])
        except (LLMError, ValueError, sqlite3.Error) as exc:
            log.warning("Reading passages for the search by meaning failed: %s", exc)
            self._rest = time.monotonic() + AGAIN

    def _save(self, rows: list[tuple[str, bytes]]) -> None:
        with closing(self._db()) as db, db:
            db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)", rows)
            if db.execute("SELECT count(*) FROM vectors").fetchone()[0] > MOST:
                db.execute("DELETE FROM vectors")  # made again for the stories that are played

    async def near(self, said: str, texts: list[str]) -> dict[str, float]:
        """How close each known passage comes to what the player asks, or nothing: when they don't ask, without a model, or when it takes too long."""
        if not said or not ASKING.search(said) or not self.path.is_file():
            return {}
        try:
            async with asyncio.timeout(PATIENCE):
                if not (model := await self.model()) or not (saved := await asyncio.to_thread(self._saved, model, texts)):
                    return {}
                (asked,), = [await self.roles.client.embed(model, [ASK + said[:2000]], PATIENCE)]
                return await asyncio.to_thread(self._compare, asked, saved)
        except TimeoutError:
            log.info("The search by meaning took too long; the words had to do.")
        except (LLMError, ValueError, sqlite3.Error) as exc:
            log.warning("The search by meaning failed: %s", exc)
            self._rest = time.monotonic() + AGAIN
        return {}

    @staticmethod
    def _compare(asked: list[float], saved: dict[str, bytes]) -> dict[str, float]:
        out = {}
        for text, data in saved.items():
            own = array("f")
            own.frombytes(data)
            if len(own) == len(asked):
                out[text] = _dot(asked, own.tolist())
        return out


def everything(world: World, turns: list[dict]) -> list[str]:
    """All that is worth finding: what is saved about people and places, and every passage."""
    from .memory import saved_facts
    return list(dict.fromkeys([*(" ".join(t.split()) for _, t in saved_facts(world)), *(p for t in turns for p in pieces(t["text"]))]))
