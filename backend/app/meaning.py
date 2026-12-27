"""Finds old passages and the cards of a world by what they mean, when they share no words with what the player writes. A small model turns texts into numbers, on the processor,
so that the story model keeps the graphics card. Without such a model the word search goes on alone.

The numbers are kept in a file of their own beside the stories. They hold no text and can be made again at any time, so no backup needs them.
"""
import asyncio
import hashlib
import logging
import math
import re
import sqlite3
import statistics
import time
from array import array
from contextlib import closing
from pathlib import Path

from .llm import LLMError
from .roles import Roles
from .world import World

log = logging.getLogger("storyteller.meaning")

ASK = "Instruct: Given what a player writes in an interactive story, retrieve earlier passages of the story that it refers to\nQuery:"
CARD = "Instruct: Given what a player writes in an interactive story, retrieve the card of the person, place, group or thing that it describes\nQuery:"
# How near a card must come. Some card is always the nearest, and a wrong one is worse than none. Measured on four worlds with 40 descriptions
# of a card and 160 plain actions: two in three are found, and one plain action in fifty brings a card nobody meant.
CLOSE = 0.52
SMALL = 0.06  # so much nearer when it isn't a person, a place, a group or a law: things and lore resemble every other sentence
APART = 3.6  # and so far above the usual card, in standard deviations, because other models count in another scale
ENOUGH = 40  # cards that takes
PIECE = 420  # letters of a passage
BATCH = 8  # passages at once; the player's next action waits for no more than one batch
FITS = 8  # cards at most; those the narrator gets anyway are among them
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

    async def near(self, said: str, texts: list[str], cards: dict[str, str] | None = None) -> tuple[dict[str, float], list[str]]:
        """How close each known passage comes to what the player asks, and which cards ({text: id}) they describe, best first.
        Nothing without a model or when it takes too long. Passages only when they ask; a card also when they do something, as in "I go back to the hideout"."""
        texts = texts if ASKING.search(said) else []
        if not said.strip() or not (texts or cards) or not self.path.is_file():
            return {}, []
        try:
            async with asyncio.timeout(PATIENCE):
                if not (model := await self.model()) or not (saved := await asyncio.to_thread(self._saved, model, [*texts, *(cards or {})])):
                    return {}, []
                asked = await self.roles.client.embed(model, [k + said[:2000] for k, wanted in ((ASK, texts), (CARD, cards)) if wanted], PATIENCE)
                passages = await asyncio.to_thread(self._compare, asked[0], {t: saved[t] for t in texts if t in saved}) if texts else {}
                fits = await asyncio.to_thread(self._compare, asked[-1], {t: saved[t] for t in cards if t in saved}) if cards else {}
                return passages, chosen({cards[t]: close for t, close in fits.items()})
        except TimeoutError:
            log.info("The search by meaning took too long; the words had to do.")
        except (LLMError, ValueError, sqlite3.Error) as exc:
            log.warning("The search by meaning failed: %s", exc)
            self._rest = time.monotonic() + AGAIN
        return {}, []

    @staticmethod
    def _compare(asked: list[float], saved: dict[str, bytes]) -> dict[str, float]:
        out = {}
        for text, data in saved.items():
            own = array("f")
            own.frombytes(data)
            if len(own) == len(asked):
                out[text] = _dot(asked, own.tolist())
        return out


def chosen(fits: dict[str, float]) -> list[str]:
    """The cards ({id: how near}) that are really meant, best first."""
    if not fits:
        return []
    usual, spread = statistics.fmean(fits.values()), statistics.pstdev(fits.values())
    least = usual + APART * spread if len(fits) >= ENOUGH else -1
    near = lambda k: fits[k] - (0 if k.partition(".")[0] in ("character", "location", "faction", "law") else SMALL)  # noqa: E731
    return sorted((k for k in fits if near(k) >= CLOSE and fits[k] >= least), key=near, reverse=True)[:FITS]


def of_world(atlas) -> dict[str, str]:
    """{text: id} of the cards that aren't in the notes anyway, without their secrets. Events and quests wait for their own moment."""
    if not atlas:
        return {}
    if not hasattr(atlas, "_by_meaning"):
        atlas._by_meaning = {" ".join(atlas.open_text(k).split())[:PIECE]: k for k, c in atlas.cards.items() if c.get("use") not in ("always", "editor_only") and c["type"] not in ("event", "quest")}
    return atlas._by_meaning


def everything(world: World, turns: list[dict]) -> list[str]:
    """All that is worth finding: what is saved about people and places, and every passage."""
    from .memory import saved_facts
    return list(dict.fromkeys([*(" ".join(t.split()) for _, t in saved_facts(world)), *(p for t in turns for p in pieces(t["text"]))]))
