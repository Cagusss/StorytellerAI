"""SQLite storage. Every method commits before it returns, so each turn is saved as it happens."""
import copy
import json
import re
import sqlite3
import uuid
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .atlas import GROUPS, Atlas
from .reversal import CantUndo, carry, reverse, toggle
from .rules import RULE_SETS
from .settings import HOUSE, renewed
from .styles import MOST
from .speech import carry_over
from .world import World
from .worldfile import swap_refs

SCHEMA_VERSION = 12
EXPORT_FORMAT = "storyteller-story"
EXPORT_VERSION = 2

SCHEMA = """
CREATE TABLE stories (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    world TEXT NOT NULL,
    tone TEXT NOT NULL,
    opening TEXT NOT NULL,
    rules_mode TEXT NOT NULL CHECK (rules_mode IN ('simple_d20', 'dnd5e')),
    state TEXT NOT NULL DEFAULT '{}',
    base_state TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- sheet holds one object per rule set, so switching rules never discards the other set's values.
CREATE TABLE characters (
    id INTEGER PRIMARY KEY,
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    is_player INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    sheet TEXT NOT NULL DEFAULT '{"simple_d20": {}, "dnd5e": {}}'
);
-- undo_group is NULL for live turns; undone turns keep the number of the undo that hid them.
CREATE TABLE turns (
    id INTEGER PRIMARY KEY,
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('opening', 'narrator', 'do', 'say', 'story')),
    active_version INTEGER NOT NULL DEFAULT 0,
    undo_group INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (story_id, seq)
);
-- state_snapshot is the world state right after this version of the turn.
CREATE TABLE turn_versions (
    id INTEGER PRIMARY KEY,
    turn_id INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    model TEXT,
    rules_mode TEXT NOT NULL,
    stopped INTEGER NOT NULL DEFAULT 0,
    state_snapshot TEXT,
    meta TEXT,
    created_at TEXT NOT NULL,
    edited_at TEXT,
    UNIQUE (turn_id, idx)
);
CREATE TABLE rules_switches (
    id INTEGER PRIMARY KEY,
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    after_seq INTEGER NOT NULL,
    from_mode TEXT NOT NULL,
    to_mode TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# New in version 2. base_state (above) is the world before the first turn; meta holds a turn's roll and changes.
SCHEMA_V2 = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE story_settings (
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (story_id, key)
);
CREATE TABLE model_profiles (name TEXT PRIMARY KEY, profile TEXT, test TEXT);
-- The image queue and the gallery are the same table, so queued work survives a restart.
CREATE TABLE images (
    id TEXT PRIMARY KEY,
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    turn_id INTEGER REFERENCES turns(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (kind IN ('entry', 'scene', 'character', 'location')),
    subject TEXT,
    prompt TEXT,
    params TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('queued', 'writing', 'starting', 'drawing', 'done', 'failed', 'cancelled')),
    error TEXT,
    seconds REAL,
    created_at TEXT NOT NULL
);
"""

# New in version 3: characters kept outside any story.
SCHEMA_V3 = """
CREATE TABLE library (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# New in version 4: worlds that several stories share. `added_by` and `story_key` say where a card found in play came from;
# `hidden` keeps such a card out of the world while the turn that found it is undone.
SCHEMA_V4 = """
CREATE TABLE worlds (
    id TEXT PRIMARY KEY,
    head TEXT NOT NULL,
    starts TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE world_cards (
    world_id TEXT NOT NULL REFERENCES worlds(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    card TEXT NOT NULL,
    edited INTEGER NOT NULL DEFAULT 0,
    added_by TEXT NOT NULL DEFAULT '',
    story_key TEXT NOT NULL DEFAULT '',
    hidden INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (world_id, id)
);
CREATE INDEX world_cards_by_story ON world_cards (added_by);
ALTER TABLE stories ADD COLUMN world_id TEXT REFERENCES worlds(id) ON DELETE SET NULL;
"""

# New in version 5: any rule set the app knows, instead of a fixed list of two. SQLite can't drop a check, so the table is made anew.
STORY_COLUMNS = "id, title, world, tone, opening, rules_mode, state, base_state, created_at, updated_at, world_id"
SCHEMA_V5 = f"""
CREATE TABLE stories_new (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    world TEXT NOT NULL,
    tone TEXT NOT NULL,
    opening TEXT NOT NULL,
    rules_mode TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT '{{}}',
    base_state TEXT NOT NULL DEFAULT '{{}}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    world_id TEXT REFERENCES worlds(id) ON DELETE SET NULL
);
INSERT INTO stories_new ({STORY_COLUMNS}) SELECT {STORY_COLUMNS} FROM stories;
DROP TABLE stories;
ALTER TABLE stories_new RENAME TO stories;
"""

# New in version 6: summaries of earlier parts of a story. `key` is made from the text they stand for, so a changed part gets a new one.
SCHEMA_V6 = """
CREATE TABLE memories (
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    text TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 1,
    edited INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (story_id, key)
);
"""

# New in version 7: pictures can belong to a card of a world instead of a story. `subject` is the id of that card then.
IMAGE_COLUMNS = "id, story_id, turn_id, kind, subject, prompt, params, status, error, seconds, created_at"
SCHEMA_V7 = f"""
CREATE TABLE images_new (
    id TEXT PRIMARY KEY,
    story_id TEXT REFERENCES stories(id) ON DELETE CASCADE,
    world_id TEXT REFERENCES worlds(id) ON DELETE CASCADE,
    turn_id INTEGER REFERENCES turns(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (kind IN ('entry', 'scene', 'character', 'location', 'card')),
    subject TEXT,
    prompt TEXT,
    params TEXT NOT NULL DEFAULT '{{}}',
    status TEXT NOT NULL CHECK (status IN ('queued', 'writing', 'starting', 'drawing', 'done', 'failed', 'cancelled')),
    error TEXT,
    seconds REAL,
    created_at TEXT NOT NULL,
    CHECK ((story_id IS NULL) != (world_id IS NULL))
);
INSERT INTO images_new ({IMAGE_COLUMNS}) SELECT {IMAGE_COLUMNS} FROM images ORDER BY rowid;
DROP TABLE images;
ALTER TABLE images_new RENAME TO images;
"""

# New in version 8: what was sent to the text model for each reply, word for word. `data` is compressed.
SCHEMA_V8 = """
CREATE TABLE calls (
    id INTEGER PRIMARY KEY,
    story_id TEXT NOT NULL REFERENCES stories(id) ON DELETE CASCADE,
    turn_id INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    data BLOB NOT NULL
);
CREATE INDEX calls_of_turn ON calls (turn_id);
CREATE INDEX calls_of_story ON calls (story_id);
"""

# New in version 9: videos wait in the same queue as pictures.
SCHEMA_V9 = """
ALTER TABLE images ADD COLUMN media TEXT NOT NULL DEFAULT 'picture';
"""

SCHEMA_V10 = """
CREATE TABLE styles (id TEXT PRIMARY KEY, data TEXT NOT NULL, created_at TEXT NOT NULL);
"""

# New in version 11: a deleted story can be had back for a while, and a copy says what it was copied from.
SCHEMA_V11 = """
ALTER TABLE stories ADD COLUMN deleted_at TEXT;
ALTER TABLE stories ADD COLUMN copied_from TEXT NOT NULL DEFAULT '';
"""

# New in version 12: clothes are apart from looks on every card. The tables stay the same, but an older app would lose them,
# and the copy that is made before every step keeps the cards as they were.
SCHEMA_V12 = ""

UPGRADE_1_TO_2 = """
ALTER TABLE stories ADD COLUMN base_state TEXT NOT NULL DEFAULT '{}';
ALTER TABLE turn_versions ADD COLUMN meta TEXT;
INSERT INTO story_settings SELECT id, 'models.narrator', json_quote(model) FROM stories;
INSERT OR IGNORE INTO model_profiles (name, profile)
    SELECT model, json_object('num_ctx', num_ctx, 'max_tokens', max_tokens, 'temperature', temperature,
        'think', json(CASE think WHEN 1 THEN 'true' ELSE 'false' END))
    FROM stories ORDER BY updated_at DESC;
ALTER TABLE stories DROP COLUMN model;
ALTER TABLE stories DROP COLUMN num_ctx;
ALTER TABLE stories DROP COLUMN max_tokens;
ALTER TABLE stories DROP COLUMN temperature;
ALTER TABLE stories DROP COLUMN think;
"""

STORY_FIELDS = ("title", "world", "tone", "opening", "rules_mode")


class NotFound(Exception):
    pass


class Invalid(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._atlases: dict[str, tuple[int, Atlas]] = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            new = ["", SCHEMA_V2, SCHEMA_V3, SCHEMA_V4, SCHEMA_V5, SCHEMA_V6, SCHEMA_V7, SCHEMA_V8, SCHEMA_V9, SCHEMA_V10, SCHEMA_V11, SCHEMA_V12]  # what each version added
            steps = {n: "".join(new[n:]) for n in range(1, SCHEMA_VERSION)}
            steps |= {0: SCHEMA + steps[1], 1: SCHEMA_V2 + UPGRADE_1_TO_2 + steps[2]}
            if version in steps:
                if version:
                    self._back_up(db, version)
                # With the links between tables switched on, replacing the table of stories would delete all their turns.
                db.executescript(f"PRAGMA foreign_keys = OFF; BEGIN; {steps[version]} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT; PRAGMA foreign_keys = ON;")
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f"{self.path} was made by a different version of this app.")

    def _back_up(self, db, version: int) -> None:
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        copy = sqlite3.connect(folder / f"{self.path.stem}-v{version}-{stamp}.db")
        try:
            db.backup(copy)
        finally:
            copy.close()

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    # --- what was sent to the model ---

    def save_calls(self, story_id: str, turn_id: int, version: int, calls: list[dict], keep: int | None) -> None:
        """Adds to one reply, and drops what is older than the last `keep` replies."""
        with self._db() as db:
            db.executemany("INSERT INTO calls (story_id, turn_id, version, data) VALUES (?, ?, ?, ?)",
                           [(story_id, turn_id, version, zlib.compress(json.dumps(c, ensure_ascii=False).encode(), 6)) for c in calls])
            if keep is not None:
                db.execute("DELETE FROM calls WHERE story_id = ? AND turn_id NOT IN (SELECT id FROM turns WHERE story_id = ? AND kind = 'narrator' ORDER BY seq DESC LIMIT ?)", (story_id, story_id, keep))

    def calls(self, story_id: str, turn_id: int) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT id, version, data FROM calls WHERE story_id = ? AND turn_id = ? ORDER BY id", (story_id, turn_id)).fetchall()
        return [{"id": r["id"], "version": r["version"], **json.loads(zlib.decompress(r["data"]))} for r in rows]

    # --- summaries of earlier parts ---

    def memories(self, story_id: str) -> dict[str, dict]:
        with self._db() as db:
            return {r["key"]: dict(r) for r in db.execute("SELECT key, text, level, edited FROM memories WHERE story_id = ?", (story_id,))}

    def save_memory(self, story_id: str, key: str, text: str, level: int = 1, edited: bool = False) -> None:
        with self._db() as db:
            if db.execute("SELECT 1 FROM stories WHERE id = ?", (story_id,)).fetchone():
                db.execute("INSERT INTO memories (story_id, key, text, level, edited, created_at) VALUES (?, ?, ?, ?, ?, ?) "
                           "ON CONFLICT DO UPDATE SET text = excluded.text, edited = excluded.edited", (story_id, key, text, level, edited, now()))

    def forget_memory(self, story_id: str, key: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM memories WHERE story_id = ? AND key = ?", (story_id, key))

    # --- settings ---

    def get_settings(self, story_id: str | None = None) -> dict:
        with self._db() as db:
            return self._settings(db, story_id)

    @staticmethod
    def _settings(db, story_id: str | None) -> dict:
        rows = (
            db.execute("SELECT key, value FROM story_settings WHERE story_id = ?", (story_id,))
            if story_id else db.execute("SELECT key, value FROM settings")
        )
        return renewed({r["key"]: json.loads(r["value"]) for r in rows})

    def change_settings(self, changes: dict, reset: list[str] = (), story_id: str | None = None) -> None:
        with self._db() as db:
            if story_id and not db.execute("SELECT 1 FROM stories WHERE id = ?", (story_id,)).fetchone():
                raise NotFound("That story no longer exists.")
            self._save_settings(db, changes, reset, story_id)

    @staticmethod
    def _save_settings(db, changes: dict, reset, story_id: str | None) -> None:
        table, where, base = ("story_settings", "story_id = ? AND ", (story_id,)) if story_id else ("settings", "", ())
        for key in {*changes, *reset}:
            db.execute(f"DELETE FROM {table} WHERE {where}key = ?", (*base, key))
        db.executemany(
            f"INSERT INTO {table} VALUES ({'?, ' * len(base)}?, ?)",
            [(*base, k, json.dumps(v)) for k, v in changes.items()],
        )

    # --- the player's own styles ---

    def styles(self) -> list[dict]:
        with self._db() as db:
            return [{"id": r["id"], **json.loads(r["data"])} for r in db.execute("SELECT id, data FROM styles ORDER BY created_at, rowid")]

    def save_style(self, style: dict, id_: str = "") -> str:
        """A new one, or without a change of its id the one there is."""
        with self._db() as db:
            if id_:
                if not db.execute("UPDATE styles SET data = ? WHERE id = ?", (json.dumps(style), id_)).rowcount:
                    raise NotFound("That style no longer exists.")
                return id_
            if db.execute("SELECT COUNT(*) FROM styles").fetchone()[0] >= MOST:
                raise Invalid(f"There are {MOST} styles of your own already. Delete one first.")
            id_ = f"own-{uuid.uuid4().hex[:8]}"
            db.execute("INSERT INTO styles VALUES (?, ?, ?)", (id_, json.dumps(style), now()))
            return id_

    def delete_style(self, id_: str) -> None:
        """Whatever wore it is dark again."""
        with self._db() as db:
            if not db.execute("DELETE FROM styles WHERE id = ?", (id_,)).rowcount:
                raise NotFound("That style no longer exists.")
            db.execute("DELETE FROM settings WHERE key = 'interface.theme' AND value = ?", (json.dumps(id_),))
            db.execute("UPDATE story_settings SET value = '\"dark\"' WHERE key = 'interface.theme' AND value = ?", (json.dumps(id_),))

    def get_profile(self, name: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT profile, test FROM model_profiles WHERE name = ?", (name,)).fetchone()
        return {k: json.loads(row[k]) if row and row[k] else None for k in ("profile", "test")}

    def save_profile(self, name: str, *, profile: dict | None = None, test: dict | None = None) -> None:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO model_profiles (name) VALUES (?)", (name,))
            for column, value in (("profile", profile), ("test", test)):
                if value is not None:
                    db.execute(f"UPDATE model_profiles SET {column} = ? WHERE name = ?", (json.dumps(value), name))

    def reset_profile(self, name: str) -> None:
        with self._db() as db:
            db.execute("UPDATE model_profiles SET profile = NULL WHERE name = ?", (name,))

    def carry_own(self, story_id: str, version: int) -> None:
        """What the player did after the last turn, such as gaining a level, also counts after a retry of it."""
        with self._db() as db:
            story = self._load(db, story_id)
            turn = story["turns"][-1]
            old, new = turn["versions"][version], turn["versions"][turn["active_version"]]
            own, state = carry((old["meta"] or {}).get("changes") or [], story["state"])
            if own and old is not new:
                meta = {**(new["meta"] or {}), "changes": [*((new["meta"] or {}).get("changes") or []), *own]}
                db.execute("UPDATE turn_versions SET meta = ?, state_snapshot = ? WHERE turn_id = ? AND idx = ?", (json.dumps(meta), json.dumps(state), turn["id"], turn["active_version"]))
                self.restore_state(db, story_id)

    # --- characters kept outside any story ---

    def library(self) -> list[dict]:
        with self._db() as db:
            return [{**dict(r), "data": json.loads(r["data"])} for r in db.execute("SELECT * FROM library ORDER BY updated_at DESC, name")]

    def library_get(self, id_: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM library WHERE id = ?", (id_,)).fetchone()
        if row is None:
            raise NotFound("That character is no longer in the library.")
        return {**dict(row), "data": json.loads(row["data"])}

    def library_save(self, data: dict, id_: str = "") -> str:
        """Without an id, or with one that is gone, this makes a new entry."""
        with self._db() as db:
            stamp = now()
            if id_ and db.execute("UPDATE library SET name = ?, data = ?, updated_at = ? WHERE id = ?", (data["name"], json.dumps(data), stamp, id_)).rowcount:
                return id_
            id_ = uuid.uuid4().hex
            db.execute("INSERT INTO library VALUES (?, ?, ?, ?, ?)", (id_, data["name"], json.dumps(data), stamp, stamp))
            return id_

    def library_delete(self, id_: str) -> None:
        with self._db() as db:
            if not db.execute("DELETE FROM library WHERE id = ?", (id_,)).rowcount:
                raise NotFound("That character is no longer in the library.")

    # --- worlds that stories share ---

    def atlas(self, world_id: str) -> Atlas:
        with self._db() as db:
            return self._atlas(db, world_id)

    def _atlas(self, db, world_id: str) -> Atlas:
        """The world with every card that counts now. Kept in memory until it changes."""
        row = db.execute("SELECT * FROM worlds WHERE id = ?", (world_id,)).fetchone()
        if row is None:
            raise NotFound("That world no longer exists.")
        kept = self._atlases.get(world_id)
        if kept is None or kept[0] != row["revision"]:
            cards = {r["id"]: json.loads(r["card"]) for r in db.execute("SELECT id, card FROM world_cards WHERE world_id = ? AND hidden = 0 ORDER BY rowid", (world_id,))}
            kept = self._atlases[world_id] = row["revision"], Atlas(world_id, json.loads(row["head"]), json.loads(row["starts"]), cards)
        return kept[1]

    @staticmethod
    def _changed(db, world_id: str) -> None:
        db.execute("UPDATE worlds SET revision = revision + 1, updated_at = ? WHERE id = ?", (now(), world_id))

    def worlds(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("""SELECT w.id, w.head, w.updated_at,
                (SELECT COUNT(*) FROM world_cards c WHERE c.world_id = w.id AND c.hidden = 0) AS cards,
                (SELECT COUNT(*) FROM stories s WHERE s.world_id = w.id AND s.deleted_at IS NULL) AS stories FROM worlds w ORDER BY w.updated_at DESC, w.rowid DESC""")
            return [{**dict(r), "head": json.loads(r["head"])} for r in rows]

    def world(self, world_id: str) -> dict:
        with self._db() as db:
            atlas = self._atlas(db, world_id)
            marks = {r["id"]: {"edited": bool(r["edited"]), "added_by": r["added_by"]} for r in db.execute("SELECT id, edited, added_by FROM world_cards WHERE world_id = ?", (world_id,))}
            stories = [dict(r) for r in db.execute("SELECT id, title FROM stories WHERE world_id = ? AND deleted_at IS NULL ORDER BY updated_at DESC", (world_id,))]
        return {"id": world_id, "world": atlas.head, "starts": atlas.starts, "cards": list(atlas.cards.values()), "marks": marks, "stories": stories}

    def create_world(self, head: dict, cards: list[dict], starts: list[dict]) -> str:
        """`head["id"]` is kept when it is free, else it gets a number."""
        with self._db() as db:
            base, n = head["id"], 1
            while db.execute("SELECT 1 FROM worlds WHERE id = ?", (head["id"],)).fetchone():
                n += 1
                head = {**head, "id": f"{base}-{n}"}
            stamp = now()
            db.execute("INSERT INTO worlds (id, head, starts, created_at, updated_at) VALUES (?, ?, ?, ?, ?)", (head["id"], json.dumps(head), json.dumps(starts), stamp, stamp))
            self._put_cards(db, head["id"], cards)
            return head["id"]

    @staticmethod
    def _put_cards(db, world_id: str, cards: list[dict], edited: bool | None = False) -> None:
        """`edited` None leaves the mark of an existing card as it is. A card from a file no longer hangs on the story that found it."""
        db.executemany(
            """INSERT INTO world_cards (world_id, id, card, edited, updated_at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (world_id, id) DO UPDATE SET card = excluded.card, hidden = 0, updated_at = excluded.updated_at""" + ("" if edited is None else ", edited = excluded.edited" if edited else ", edited = 0, added_by = '', story_key = ''"),
            [(world_id, c["id"], json.dumps(c), int(bool(edited)), now()) for c in cards])

    def change_world(self, world_id: str, *, head: dict | None = None, starts: list | None = None, put: list[dict] = (), remove: list[str] = (), edited: bool | None = True, swap: dict[str, str] | None = None) -> None:
        """`swap` also reaches the cards of undone turns, which may come back."""
        with self._db() as db:
            if head is not None:
                db.execute("UPDATE worlds SET head = ? WHERE id = ?", (json.dumps({**head, "id": world_id}), world_id))
            if starts is not None:
                db.execute("UPDATE worlds SET starts = ? WHERE id = ?", (json.dumps(starts), world_id))
            self._put_cards(db, world_id, put, edited)
            db.executemany("DELETE FROM world_cards WHERE world_id = ? AND id = ?", [(world_id, i) for i in remove])
            if swap:
                for row in db.execute("SELECT id, card FROM world_cards WHERE world_id = ? AND hidden = 1", (world_id,)).fetchall():
                    db.execute("UPDATE world_cards SET card = ? WHERE world_id = ? AND id = ?", (json.dumps(swap_refs(json.loads(row["card"]), swap)), world_id, row["id"]))
            self._changed(db, world_id)

    def hidden_ids(self, world_id: str) -> set[str]:
        with self._db() as db:
            return {r[0] for r in db.execute("SELECT id FROM world_cards WHERE world_id = ? AND hidden = 1", (world_id,))}

    def delete_world(self, world_id: str) -> None:
        """Its stories go on without it; they keep the records of everything they have met, as the cards were last."""
        world = self.world(world_id)
        atlas = self.atlas(world_id)
        for story in world["stories"]:
            self.map_states(story["id"], atlas.follow)
        with self._db() as db:
            if not db.execute("DELETE FROM worlds WHERE id = ?", (world_id,)).rowcount:
                raise NotFound("That world no longer exists.")
        self._atlases.pop(world_id, None)

    def join_world(self, story_id: str, world_id: str | None) -> None:
        with self._db() as db:
            if not db.execute("UPDATE stories SET world_id = ? WHERE id = ?", (world_id, story_id)).rowcount:
                raise NotFound("That story no longer exists.")

    def found_in_play(self, story_id: str, keys: set[str] | None = None) -> list[dict]:
        """Give what the story found a card in its world. Every saved state learns of it, so going back and forth keeps the tie."""
        with self._db() as db:
            story = self._load(db, story_id)
            if not (atlas := story.get("atlas")):
                return []
            world = World(**story["state"])
            world._atlas = atlas
            # A turn told while a card was being made doesn't know of it yet.
            had = {r["story_key"]: r["id"] for r in db.execute("SELECT id, story_key FROM world_cards WHERE world_id = ? AND added_by = ? AND story_key != ''", (atlas.id, story_id))}
            hidden = {r[0] for r in db.execute("SELECT id FROM world_cards WHERE world_id = ? AND hidden = 1", (atlas.id,))}
            made = atlas.grow(world, keys, hidden)
            new = {k: c for k, c in made.items() if k not in had and c["id"] not in atlas.cards}
            ties = {k: had.get(k, c["id"]) for k, c in made.items()}
            if not ties:
                return []
            db.executemany("INSERT INTO world_cards (world_id, id, card, added_by, story_key, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                           [(atlas.id, c["id"], json.dumps(c), story_id, k, now()) for k, c in new.items()])
            db.executemany("UPDATE world_cards SET hidden = 0 WHERE world_id = ? AND id = ?", [(atlas.id, i) for i in ties.values()])
            self._bring_back(db, atlas.id)
            self._changed(db, atlas.id)
            atlas = self._atlas(db, atlas.id)
        self.tie(story_id, atlas, ties)
        return list(new.values())

    def tie(self, story_id: str, atlas: Atlas, ties: dict[str, str]) -> None:
        def change(state: dict) -> dict | None:
            hit = False
            for group in GROUPS:
                for key, record in (state.get(group) or {}).items():
                    if key in ties and record.get("world_card") not in atlas.cards and ties[key] in atlas.cards:
                        atlas.link(record, ties[key])
                        hit = True
            return state if hit else None
        self.map_states(story_id, change)

    @staticmethod
    def _settle_world(db, story_id: str, state: str) -> None:
        """A card found in a turn that is undone leaves the world with it, and comes back with redo. One that was
        edited, that another story has met, or that a card which stays refers to, stays."""
        rows = db.execute("SELECT world_id, id, hidden FROM world_cards WHERE added_by = ? AND edited = 0", (story_id,)).fetchall()
        touched, unused = set(), {}
        for row in rows:
            tie = f'"world_card": "{row["id"]}"'
            used = tie in state or db.execute("SELECT 1 FROM stories WHERE world_id = ? AND id != ? AND instr(state, ?) LIMIT 1", (row["world_id"], story_id, tie)).fetchone()
            if used and row["hidden"]:
                db.execute("UPDATE world_cards SET hidden = 0 WHERE world_id = ? AND id = ?", (row["world_id"], row["id"]))
                touched.add(row["world_id"])
            elif not used and not row["hidden"]:
                unused.setdefault(row["world_id"], set()).add(row["id"])
        for world_id, going in unused.items():
            texts = {r["id"]: r["card"] for r in db.execute("SELECT id, card FROM world_cards WHERE world_id = ? AND hidden = 0", (world_id,))}
            texts[""] = db.execute("SELECT starts FROM worlds WHERE id = ?", (world_id,)).fetchone()[0]
            while needed := {i for i in going if any(f'"{i}"' in text for other, text in texts.items() if other not in going)}:
                going -= needed
            db.executemany("UPDATE world_cards SET hidden = 1 WHERE world_id = ? AND id = ?", [(world_id, i) for i in going])
            if going:
                touched.add(world_id)
        for world_id in touched:
            Store._bring_back(db, world_id)
            Store._changed(db, world_id)

    @staticmethod
    def _bring_back(db, world_id: str) -> None:
        """A card that came back may refer to one that is still hidden."""
        texts = {hidden: {r["id"]: r["card"] for r in db.execute("SELECT id, card FROM world_cards WHERE world_id = ? AND hidden = ?", (world_id, hidden))} for hidden in (0, 1)}
        while back := {i for i in texts[1] if any(f'"{i}"' in text for text in texts[0].values())}:
            texts[0].update({i: texts[1].pop(i) for i in back})
            db.executemany("UPDATE world_cards SET hidden = 0 WHERE world_id = ? AND id = ?", [(world_id, i) for i in back])

    # --- images ---

    @staticmethod
    def _image(row) -> dict:
        return {**dict(row), "params": json.loads(row["params"])}

    def add_image(self, story_id: str, kind: str, turn_id: int | None, subject: str | None, prompt: str | None,
                  auto: bool = False, media: str = "picture", params: dict | None = None) -> dict:
        image_id = uuid.uuid4().hex
        with self._db() as db:
            if not db.execute("SELECT 1 FROM stories WHERE id = ?", (story_id,)).fetchone():
                raise NotFound("That story no longer exists.")
            if turn_id is not None and not db.execute(
                "SELECT 1 FROM turns WHERE id = ? AND story_id = ?", (turn_id, story_id)
            ).fetchone():
                raise NotFound("That entry no longer exists.")
            db.execute(
                "INSERT INTO images (id, story_id, turn_id, kind, subject, prompt, params, media, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                (image_id, story_id, turn_id, kind, subject, prompt, json.dumps({"auto": True} if auto else params or {}), media, now()),
            )
        return self.get_image(image_id)

    def add_world_image(self, world_id: str, kind: str, card_id: str, prompt: str | None, params: dict | None = None) -> dict:
        image_id = uuid.uuid4().hex
        with self._db() as db:
            if not db.execute("SELECT 1 FROM world_cards WHERE world_id = ? AND id = ?", (world_id, card_id)).fetchone():
                raise NotFound("That card no longer exists.")
            db.execute("INSERT INTO images (id, world_id, kind, subject, prompt, params, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?)",
                       (image_id, world_id, kind, card_id, prompt, json.dumps(params or {}), now()))
        return self.get_image(image_id)

    def world_images(self, world_id: str) -> list[dict]:
        """Oldest first. One the player picked counts as the newest."""
        with self._db() as db:
            rows = [self._image(r) for r in db.execute("SELECT * FROM images WHERE world_id = ? AND media = 'picture' ORDER BY created_at, rowid", (world_id,))]
        return sorted(rows, key=lambda i: i["params"].get("picked", 0))

    def move_world_images(self, world_id: str, gone: str, keep: str) -> None:
        with self._db() as db:
            db.execute("UPDATE images SET subject = ? WHERE world_id = ? AND subject = ?", (keep, world_id, gone))

    def get_image(self, image_id: str) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM images WHERE id = ?", (image_id,)).fetchone()
        if row is None:
            raise NotFound("That image no longer exists.")
        return self._image(row)

    def list_images(self, story_id: str) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM images WHERE story_id = ? AND media = 'picture' ORDER BY created_at, rowid", (story_id,))
            return [self._image(r) for r in rows]

    def list_videos(self, story_id: str) -> list[dict]:
        """Apart from the pictures, so that a video is never taken for a portrait, a background or a cover."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM images WHERE story_id = ? AND media = 'video' ORDER BY created_at, rowid", (story_id,))
            return [self._image(r) for r in rows]

    def finished_videos(self) -> list[dict]:
        with self._db() as db:
            return [self._image(r) for r in db.execute("SELECT * FROM images WHERE media = 'video' AND status = 'done' ORDER BY created_at, rowid")]

    def update_image(self, image_id: str, **changes) -> None:
        if "params" in changes:
            changes["params"] = json.dumps(changes["params"])
        with self._db() as db:
            db.execute(
                f"UPDATE images SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                (*changes.values(), image_id),
            )

    def queued_images(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM images WHERE status = 'queued' ORDER BY created_at, rowid")
            return [self._image(r) for r in rows]

    def requeue_unfinished_images(self) -> None:
        with self._db() as db:
            db.execute("UPDATE images SET status = 'queued' WHERE status IN ('writing', 'starting', 'drawing')")

    def delete_image(self, image_id: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM images WHERE id = ?", (image_id,))

    # --- stories ---

    def list_stories(self) -> list[dict]:
        with self._db() as db:
            rows = db.execute(
                """SELECT s.id, s.title, s.rules_mode, s.updated_at, s.copied_from, c.name AS player_name,
                    (SELECT i.id FROM images i WHERE i.story_id = s.id AND i.status = 'done' AND i.media = 'picture'
                        ORDER BY i.created_at DESC, i.rowid DESC LIMIT 1) AS cover,
                    (SELECT COUNT(*) FROM turns t WHERE t.story_id = s.id AND t.undo_group IS NULL) AS turn_count
                FROM stories s LEFT JOIN characters c ON c.story_id = s.id AND c.is_player = 1
                WHERE s.deleted_at IS NULL
                ORDER BY s.updated_at DESC, s.rowid DESC"""
            )
            return [dict(r) for r in rows]

    def create_story(self, fields: dict, player: dict, settings: dict | None = None, world_id: str | None = None, state: dict | None = None) -> str:
        with self._db() as db:
            story_id = self._insert_story(db, fields, player)
            self._save_settings(db, settings or {}, (), story_id)
            db.execute("UPDATE stories SET world_id = ?, base_state = ? WHERE id = ?", (world_id, json.dumps({**(state or {}), "rules_mode": fields["rules_mode"]}), story_id))
            if fields["opening"].strip():
                self._insert_turn(db, story_id, 1, "opening", fields["opening"].strip(), fields["rules_mode"], state=state)
            self.restore_state(db, story_id)
        return story_id

    def _insert_story(self, db, fields: dict, player: dict) -> str:
        story_id, stamp = uuid.uuid4().hex, now()
        db.execute(
            f"INSERT INTO stories (id, {', '.join(STORY_FIELDS)}, created_at, updated_at) "
            f"VALUES (?, {', '.join('?' * len(STORY_FIELDS))}, ?, ?)",
            (story_id, *(fields[f] for f in STORY_FIELDS), stamp, stamp),
        )
        sheet = {mode: {} for mode in RULE_SETS} | (player.get("sheet") or {})
        db.execute(
            "INSERT INTO characters (story_id, is_player, name, description, sheet) VALUES (?, 1, ?, ?, ?)",
            (story_id, player["name"], player["description"], json.dumps(sheet)),
        )
        return story_id

    def get_story(self, story_id: str) -> dict:
        with self._db() as db:
            return self._load(db, story_id)

    def _load(self, db, story_id: str) -> dict:
        row = db.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
        if row is None or row["deleted_at"]:
            raise NotFound("That story no longer exists.")
        story = {k: row[k] for k in row.keys() if k != "deleted_at"}
        story["state"] = json.loads(story["state"])
        story["base_state"] = json.loads(story["base_state"])
        story["settings"] = self._settings(db, story_id)
        everywhere = self._settings(db, None)
        story["house"] = ({"world.random_events": "off"} if story["settings"].get("world.random_events", everywhere.get("world.random_events")) == 0 else {}) | (
            {} if story["settings"].get("bonds.everyday", everywhere.get("bonds.everyday", True)) else {"bonds.everyday": "off"}) | (
            {} if story["settings"].get("world.matter", everywhere.get("world.matter", True)) else {"world.matter": "off"}) | {k: v for k in HOUSE if (v := story["settings"].get(k, everywhere.get(k)))}
        if story["world_id"]:
            story["atlas"] = self._atlas(db, story["world_id"])
            story["atlas"].follow(story["state"])
        player = db.execute(
            "SELECT name, description, sheet FROM characters WHERE story_id = ? AND is_player = 1", (story_id,)
        ).fetchone()
        story["player"] = {**dict(player), "sheet": json.loads(player["sheet"])}
        versions: dict[int, list[dict]] = {}
        for v in db.execute(
            "SELECT v.* FROM turn_versions v JOIN turns t ON t.id = v.turn_id "
            "WHERE t.story_id = ? AND t.undo_group IS NULL ORDER BY v.turn_id, v.idx", (story_id,)
        ):
            versions.setdefault(v["turn_id"], []).append(
                {
                    "text": v["text"], "model": v["model"], "rules_mode": v["rules_mode"],
                    "stopped": bool(v["stopped"]), "created_at": v["created_at"], "edited_at": v["edited_at"],
                    "state_snapshot": json.loads(v["state_snapshot"]) if v["state_snapshot"] else None,
                    "meta": json.loads(v["meta"]) if v["meta"] else None,
                }
            )
        story["turns"] = [
            {
                "id": t["id"], "seq": t["seq"], "kind": t["kind"], "active_version": t["active_version"],
                "text": versions[t["id"]][t["active_version"]]["text"], "versions": versions[t["id"]],
                "created_at": t["created_at"],
            }
            for t in db.execute(
                "SELECT * FROM turns WHERE story_id = ? AND undo_group IS NULL ORDER BY seq", (story_id,)
            )
        ]
        story["rules_switches"] = [
            dict(r) for r in db.execute(
                "SELECT after_seq, from_mode, to_mode, created_at FROM rules_switches "
                "WHERE story_id = ? ORDER BY id", (story_id,)
            )
        ]
        story["can_redo"] = db.execute(
            "SELECT 1 FROM turns WHERE story_id = ? AND undo_group IS NOT NULL LIMIT 1", (story_id,)
        ).fetchone() is not None
        return story

    def update_story(self, story_id: str, changes: dict, player: dict | None = None) -> dict:
        with self._db() as db:
            story = self._load(db, story_id)
            new_mode = changes.get("rules_mode", story["rules_mode"])
            if new_mode != story["rules_mode"]:
                last_seq = story["turns"][-1]["seq"] if story["turns"] else 0
                db.execute(
                    "INSERT INTO rules_switches (story_id, after_seq, from_mode, to_mode, created_at) "
                    "VALUES (?, ?, ?, ?, ?)", (story_id, last_seq, story["rules_mode"], new_mode, now()),
                )
            for name in STORY_FIELDS:
                if name in changes:
                    db.execute(f"UPDATE stories SET {name} = ? WHERE id = ?", (changes[name], story_id))
            for name in ("name", "description"):
                if player and name in player:
                    db.execute(
                        f"UPDATE characters SET {name} = ? WHERE story_id = ? AND is_player = 1",
                        (player[name], story_id),
                    )
            self.restore_state(db, story_id)  # carries the rules mode
            self._touch(db, story_id)
            return self._load(db, story_id)

    def bin_story(self, story_id: str) -> None:
        """Out of sight, and still there for 30 days."""
        with self._db() as db:
            if not db.execute("UPDATE stories SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL", (now(), story_id)).rowcount:
                raise NotFound("That story no longer exists.")

    def restore_story(self, story_id: str) -> None:
        with self._db() as db:
            if not db.execute("UPDATE stories SET deleted_at = NULL WHERE id = ? AND deleted_at IS NOT NULL", (story_id,)).rowcount:
                raise NotFound("That story isn't among the deleted ones any more.")

    def deleted_stories(self) -> list[dict]:
        with self._db() as db:
            return [dict(r) for r in db.execute("SELECT id, title, deleted_at, (SELECT count(*) FROM turns t WHERE t.story_id = stories.id AND t.undo_group IS NULL) AS turn_count "
                                                "FROM stories WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC")]

    def copy_story(self, story_id: str, title: str, until: int | None = None, then: "Store | None" = None) -> tuple[str, list[tuple[str, str, str]]]:
        """A story of its own with everything up to the entry `until`, and which files of pictures and videos to copy: (old id, new id, media).
        `then`: another database it is taken from, as from a backup."""
        with (then or self)._db() as old:
            story = (then or self)._load(old, story_id)
            turns = [t for t in story["turns"]]
            if until is not None:
                if all(t["id"] != until for t in turns):
                    raise NotFound("That entry no longer exists.")
                turns = turns[:next(i for i, t in enumerate(turns) if t["id"] == until) + 1]
            rows = lambda what: [dict(r) for r in old.execute(what, (story_id,))]  # noqa: E731
            people = rows("SELECT is_player, name, description, sheet FROM characters WHERE story_id = ?")
            settings = rows("SELECT key, value FROM story_settings WHERE story_id = ?")
            memories = rows("SELECT key, text, level, edited, created_at FROM memories WHERE story_id = ?")
            switches = rows("SELECT after_seq, from_mode, to_mode, created_at FROM rules_switches WHERE story_id = ? ORDER BY id")
            images = rows("SELECT * FROM images WHERE story_id = ? AND status = 'done' ORDER BY created_at, rowid")
            base = old.execute("SELECT base_state FROM stories WHERE id = ?", (story_id,)).fetchone()[0]
        last = turns[-1] if turns else None
        fields = {f: story[f] for f in STORY_FIELDS}
        if until is not None:
            later = [s for s in switches if s["after_seq"] > last["seq"]]
            switches = [s for s in switches if s["after_seq"] <= last["seq"]]
            if later:
                fields["rules_mode"] = later[0]["from_mode"]
            state = last["versions"][last["active_version"]]["state_snapshot"] or story["base_state"]
            here = {("character", k) for k in state.get("characters") or {}} | {("location", k) for k in state.get("locations") or {}}
            entries = {t["id"] for t in turns}
            images = [i for i in images if (i["turn_id"] in entries if i["turn_id"] else i["kind"] not in ("character", "location") or not i["subject"] or (i["kind"], i["subject"]) in here)]
        new = uuid.uuid4().hex
        ids = {story_id: new} | {i["id"]: uuid.uuid4().hex for i in images}
        named = lambda text: re.sub(r"[0-9a-f]{32}", lambda m: ids.get(m[0], m[0]), text)  # noqa: E731
        entry: dict[int, int] = {}

        def carried(state: dict | None) -> str | None:
            """A saved state, whose facts say which entry they come from."""
            if state is None:
                return None
            for fact in (state.get("facts") or {}).values():
                fact["source"] = entry.get(fact.get("source"), 0)
            return named(json.dumps(state))

        with self._db() as db:
            stamp = now()
            db.execute(f"INSERT INTO stories (id, {', '.join(STORY_FIELDS)}, base_state, world_id, copied_from, created_at, updated_at) "
                       f"VALUES (?, {', '.join('?' * len(STORY_FIELDS))}, ?, (SELECT id FROM worlds WHERE id = ?), ?, ?, ?)",
                       (new, *({**fields, "title": title}[f] for f in STORY_FIELDS), named(base), story["world_id"], "" if then else story["title"], stamp, stamp))
            db.executemany("INSERT INTO characters (story_id, is_player, name, description, sheet) VALUES (?, ?, ?, ?, ?)", [(new, *p.values()) for p in people])
            db.executemany("INSERT INTO story_settings (story_id, key, value) VALUES (?, ?, ?)", [(new, *s.values()) for s in settings])
            db.executemany("INSERT INTO memories (story_id, key, text, level, edited, created_at) VALUES (?, ?, ?, ?, ?, ?)", [(new, *m.values()) for m in memories])
            db.executemany("INSERT INTO rules_switches (story_id, after_seq, from_mode, to_mode, created_at) VALUES (?, ?, ?, ?, ?)", [(new, *s.values()) for s in switches])
            for t in turns:
                entry[t["id"]] = db.execute("INSERT INTO turns (story_id, seq, kind, active_version, created_at) VALUES (?, ?, ?, ?, ?)",
                                            (new, t["seq"], t["kind"], t["active_version"], t["created_at"])).lastrowid
                for n, v in enumerate(t["versions"]):
                    db.execute("INSERT INTO turn_versions (turn_id, idx, text, model, rules_mode, stopped, state_snapshot, meta, created_at, edited_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (entry[t["id"]], n, v["text"], v["model"], v["rules_mode"], int(v["stopped"]), carried(v["state_snapshot"]),
                                named(json.dumps(v["meta"])) if v["meta"] is not None else None, v["created_at"], v["edited_at"]))
            for i in images:
                i |= {"id": ids[i["id"]], "story_id": new, "turn_id": entry.get(i["turn_id"]), "params": named(i["params"])}
                db.execute(f"INSERT INTO images ({', '.join(i)}) VALUES ({', '.join('?' * len(i))})", tuple(i.values()))
            if not then and story["world_id"]:  # pictures of the world's cards that were picked for this story
                for r in db.execute("SELECT id, params FROM images WHERE world_id = ? AND instr(params, ?)", (story["world_id"], story_id)).fetchall():
                    params = json.loads(r["params"])
                    params["uses"] = {**(uses := params.get("uses") or {}), **{k.replace(story_id, new): at for k, at in uses.items() if k.startswith(story_id)}}
                    db.execute("UPDATE images SET params = ? WHERE id = ?", (json.dumps(params), r["id"]))
            self.restore_state(db, new)
        back = {n: o for o, n in ids.items()}
        return new, [(back[i["id"]], i["id"], i["media"]) for i in images]

    def delete_story(self, story_id: str) -> None:
        """For good."""
        with self._db() as db:
            if not db.execute("DELETE FROM stories WHERE id = ?", (story_id,)).rowcount:
                raise NotFound("That story no longer exists.")

    @staticmethod
    def _touch(db, story_id: str) -> None:
        db.execute("UPDATE stories SET updated_at = ? WHERE id = ?", (now(), story_id))

    # --- world state ---

    @staticmethod
    def restore_state(db, story_id: str, before_seq: int | None = None) -> dict:
        """The one place that rewinds world state. Undo, redo, retry, edit and version changes all use it.

        Sets the story's current state to the snapshot of the last live turn (or the last one before
        `before_seq`). The rules mode is a story setting, not something undo should flip back.
        """
        row = db.execute(
            """SELECT v.state_snapshot FROM turns t
            JOIN turn_versions v ON v.turn_id = t.id AND v.idx = t.active_version
            WHERE t.story_id = ? AND t.undo_group IS NULL AND t.seq < ? ORDER BY t.seq DESC LIMIT 1""",
            (story_id, before_seq if before_seq is not None else 1 << 60),
        ).fetchone()
        if row is None:
            row = db.execute("SELECT base_state AS state_snapshot FROM stories WHERE id = ?", (story_id,)).fetchone()
        state = json.loads(row["state_snapshot"]) if row["state_snapshot"] else {}
        if state.get("rules_mode") and not state.get("stats_mode"):
            state["stats_mode"] = state["rules_mode"]  # nothing has happened yet, but the rules may change all the same
        state["rules_mode"] = db.execute("SELECT rules_mode FROM stories WHERE id = ?", (story_id,)).fetchone()[0]
        text = json.dumps(state)
        db.execute("UPDATE stories SET state = ? WHERE id = ?", (text, story_id))
        Store._settle_world(db, story_id, text)
        return state

    def state_before(self, story_id: str, seq: int) -> dict:
        """What `rewind` would restore, without changing anything."""
        with self._db() as db:
            world_id = db.execute("SELECT world_id FROM stories WHERE id = ?", (story_id,)).fetchone()[0]
            atlas = self._atlas(db, world_id) if world_id else None
            state = self.restore_state(db, story_id, seq)
            db.rollback()
            return atlas.follow(state) if atlas else state

    def rewind(self, story_id: str, before_seq: int | None = None) -> dict:
        with self._db() as db:
            return self.restore_state(db, story_id, before_seq)

    # --- turns ---

    @staticmethod
    def _insert_turn(db, story_id, seq, kind, text, rules_mode, *, model=None, stopped=False, state=None, meta=None) -> int:
        stamp = now()
        turn_id = db.execute(
            "INSERT INTO turns (story_id, seq, kind, created_at) VALUES (?, ?, ?, ?)", (story_id, seq, kind, stamp)
        ).lastrowid
        Store._insert_version(db, turn_id, 0, text, model, rules_mode, stopped, state, meta)
        return turn_id

    @staticmethod
    def _insert_version(db, turn_id, idx, text, model, rules_mode, stopped, state, meta=None) -> None:
        snapshot = {**(state or {}), "rules_mode": rules_mode}
        db.execute(
            "INSERT INTO turn_versions (turn_id, idx, text, model, rules_mode, stopped, state_snapshot, meta, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (turn_id, idx, text, model, rules_mode, int(stopped), json.dumps(snapshot),
             json.dumps(meta) if meta else None, now()),
        )

    def add_turn(self, story_id: str, kind: str, text: str, *, model=None, stopped=False, state=None, meta=None) -> int:
        with self._db() as db:
            story = self._load(db, story_id)
            # A new turn starts a new future, so undone turns can no longer be redone.
            db.execute("DELETE FROM turns WHERE story_id = ? AND undo_group IS NOT NULL", (story_id,))
            seq = story["turns"][-1]["seq"] + 1 if story["turns"] else 1
            turn_id = self._insert_turn(
                db, story_id, seq, kind, text, story["rules_mode"],
                model=model, stopped=stopped, state=state or story["state"], meta=meta,
            )
            self.restore_state(db, story_id)
            self._touch(db, story_id)
            return turn_id

    def add_version(
        self, story_id: str, turn_id: int, text: str, *, model=None, stopped=False, state=None, meta=None
    ) -> None:
        """Save a retry. The caller has already rewound the state to before this turn."""
        with self._db() as db:
            story = self._load(db, story_id)
            turn = self._turn(story, turn_id)
            idx = len(turn["versions"])
            self._insert_version(
                db, turn_id, idx, text, model, story["rules_mode"], stopped, state or story["state"], meta
            )
            db.execute("UPDATE turns SET active_version = ? WHERE id = ?", (idx, turn_id))
            self.restore_state(db, story_id)
            self._touch(db, story_id)

    def save_state(self, story_id: str, state: dict, meta: dict | None = None) -> None:
        """Replace the current world. It is stored with the last live turn, so undo stays consistent."""
        with self._db() as db:
            story = self._load(db, story_id)
            if story["turns"]:
                turn = story["turns"][-1]
                where = (turn["id"], turn["active_version"])
                db.execute("UPDATE turn_versions SET state_snapshot = ? WHERE turn_id = ? AND idx = ?", (json.dumps(state), *where))
                if meta is not None:
                    db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?", (json.dumps(meta), *where))
            else:
                db.execute("UPDATE stories SET base_state = ? WHERE id = ?", (json.dumps(state), story_id))
            self.restore_state(db, story_id)
            self._touch(db, story_id)

    def toggle_change(self, story_id: str, turn_id: int, index: int) -> dict:
        """Take back one recorded change, or put it back, in the world as it is now and in every state saved since."""
        with self._db() as db:
            story = self._load(db, story_id)
            turn = self._turn(story, turn_id)
            meta = turn["versions"][turn["active_version"]]["meta"] or {}
            changes = meta.get("changes") or []
            later = [c for t in story["turns"] if t["seq"] > turn["seq"] and t["versions"]
                     for c in (t["versions"][t["active_version"]]["meta"] or {}).get("changes", [])]
            try:
                changed, _ = toggle(changes, index, later, copy.deepcopy(story["state"]))
            except CantUndo as exc:
                raise Invalid(str(exc)) from exc
            db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?",
                       (json.dumps({**meta, "changes": changed}), turn_id, turn["active_version"]))
            rows = db.execute(
                """SELECT v.rowid AS row, v.state_snapshot AS state FROM turn_versions v JOIN turns t ON t.id = v.turn_id
                WHERE t.story_id = ? AND (t.seq > ? OR (t.id = ? AND v.idx = t.active_version))""", (story_id, turn["seq"], turn_id)).fetchall()
            for row in rows:
                state = json.loads(row["state"]) if row["state"] else {}
                try:
                    reverse(state, changes[index])
                except CantUndo:
                    continue  # that moment of the story no longer has it
                db.execute("UPDATE turn_versions SET state_snapshot = ? WHERE rowid = ?", (json.dumps(state), row["row"]))
            self.restore_state(db, story_id)
            self._touch(db, story_id)
            return self._load(db, story_id)

    def map_states(self, story_id: str, change) -> None:
        """Apply `change` (state -> new state, or None for no change) to every saved state of a story."""
        with self._db() as db:
            for table, column, where in (
                ("turn_versions", "state_snapshot", "turn_id IN (SELECT id FROM turns WHERE story_id = ?)"),
                ("stories", "base_state", "id = ?"),
            ):
                rows = db.execute(f"SELECT rowid AS row, {column} AS state FROM {table} WHERE {where}", (story_id,)).fetchall()
                for row in rows:
                    new = change(json.loads(row["state"])) if row["state"] else None
                    if new is not None:
                        db.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (json.dumps(new), row["row"]))
            self.restore_state(db, story_id)

    def map_later_states(self, story_id: str, change) -> None:
        """`change` (state, turn seq -> new state, or None) for every saved state, oldest first. For what is found out about the past."""
        with self._db() as db:
            rows = db.execute("SELECT v.rowid AS row, t.seq, v.state_snapshot AS state FROM turn_versions v JOIN turns t ON t.id = v.turn_id WHERE t.story_id = ? ORDER BY t.seq, v.idx", (story_id,)).fetchall()
            for row in rows:
                if row["state"] and (new := change(json.loads(row["state"]), row["seq"])) is not None:
                    db.execute("UPDATE turn_versions SET state_snapshot = ? WHERE rowid = ?", (json.dumps(new), row["row"]))
            self.restore_state(db, story_id)

    @staticmethod
    def _turn(story: dict, turn_id: int) -> dict:
        for turn in story["turns"]:
            if turn["id"] == turn_id:
                return turn
        raise NotFound("That entry no longer exists.")

    def edit_turn(self, story_id: str, turn_id: int, text: str) -> dict:
        with self._db() as db:
            turn = self._turn(self._load(db, story_id), turn_id)
            meta = turn["versions"][turn["active_version"]]["meta"] if turn["versions"] else None
            if meta and meta.get("speakers"):
                meta = {**meta, "speakers": carry_over(turn["text"], text, meta["speakers"]), **({"moods": carry_over(turn["text"], text, meta["moods"])} if meta.get("moods") else {})}
                db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?", (json.dumps(meta), turn_id, turn["active_version"]))
            if meta and (meta.get("lines") or meta.get("uses")) and text != turn["text"]:  # who each row is meant for, and what was picked, may no longer fit
                meta = {k: v for k, v in meta.items() if k not in ("lines", "uses")}
                db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?", (json.dumps(meta) if meta else None, turn_id, turn["active_version"]))
            if meta and meta.get("ways") and text != turn["text"]:  # made for the old words
                meta = {k: v for k, v in meta.items() if k != "ways"}
                db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?", (json.dumps(meta) if meta else None, turn_id, turn["active_version"]))
            if meta and meta.get("aside"):  # rewritten by the player, so it is story now
                meta = {k: v for k, v in meta.items() if k not in ("aside", "note")}
                db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?", (json.dumps(meta), turn_id, turn["active_version"]))
            db.execute(
                "UPDATE turn_versions SET text = ?, edited_at = ? WHERE turn_id = ? AND idx = ?",
                (text, now(), turn_id, turn["active_version"]),
            )
            if turn["kind"] == "opening":
                # The prompt repeats the opening as part of the setup; the two must agree.
                db.execute("UPDATE stories SET opening = ? WHERE id = ?", (text, story_id))
            self.restore_state(db, story_id)
            self._touch(db, story_id)
            return self._load(db, story_id)

    def keep_ways(self, story_id: str, turn_id: int, idx: int, text: str, ways: list[dict]) -> None:
        """Three ways to go on belong to the text they were made for. They are no change of the story."""
        with self._db() as db:
            row = db.execute("SELECT v.text, v.meta FROM turn_versions v JOIN turns t ON t.id = v.turn_id WHERE t.story_id = ? AND t.id = ? AND v.idx = ?", (story_id, turn_id, idx)).fetchone()
            if row and row["text"] == text:
                db.execute("UPDATE turn_versions SET meta = ? WHERE turn_id = ? AND idx = ?", (json.dumps({**json.loads(row["meta"] or "{}"), "ways": ways}), turn_id, idx))

    def select_version(self, story_id: str, turn_id: int, idx: int) -> dict:
        with self._db() as db:
            turn = self._turn(self._load(db, story_id), turn_id)
            if not 0 <= idx < len(turn["versions"]):
                raise Invalid("That version doesn't exist.")
            db.execute("UPDATE turns SET active_version = ? WHERE id = ?", (idx, turn_id))
            self.restore_state(db, story_id)
            self._touch(db, story_id)
            return self._load(db, story_id)

    def undo(self, story_id: str) -> dict:
        """Hide the last reply together with the player input that caused it."""
        with self._db() as db:
            turns = self._load(db, story_id)["turns"]
            if not turns or turns[-1]["kind"] == "opening":
                raise Invalid("There is nothing to undo.")
            hide = [turns[-1]["id"]]
            if turns[-1]["kind"] == "narrator" and len(turns) > 1 and turns[-2]["kind"] in ("do", "say", "story"):
                hide.append(turns[-2]["id"])
            group = db.execute(
                "SELECT COALESCE(MAX(undo_group), 0) + 1 FROM turns WHERE story_id = ?", (story_id,)
            ).fetchone()[0]
            db.executemany("UPDATE turns SET undo_group = ? WHERE id = ?", [(group, i) for i in hide])
            self.restore_state(db, story_id)
            self._touch(db, story_id)
            return self._load(db, story_id)

    def redo(self, story_id: str) -> dict:
        with self._db() as db:
            self._load(db, story_id)
            changed = db.execute(
                "UPDATE turns SET undo_group = NULL WHERE story_id = ? AND undo_group = "
                "(SELECT MAX(undo_group) FROM turns WHERE story_id = ?)", (story_id, story_id)
            ).rowcount
            if not changed:
                raise Invalid("There is nothing to redo.")
            self.restore_state(db, story_id)
            self._touch(db, story_id)
            return self._load(db, story_id)

    # --- export / import ---

    def export_story(self, story_id: str) -> dict:
        story = self.get_story(story_id)
        return {
            "format": EXPORT_FORMAT,
            "version": EXPORT_VERSION,
            "exported_at": now(),
            "story": {f: story[f] for f in STORY_FIELDS},
            "settings": story["settings"],
            "world_id": story["world_id"],
            "base_state": story["base_state"],
            "player": story["player"],
            "turns": [{k: t[k] for k in ("seq", "kind", "active_version", "versions")} for t in story["turns"]],
            "rules_switches": story["rules_switches"],
        }

    def import_story(self, data: dict) -> str:
        """`data` has been validated by the API layer. Always creates a new story."""
        with self._db() as db:
            story_id = self._insert_story(db, data["story"], data["player"])
            self._save_settings(db, data["settings"], (), story_id)
            db.execute("UPDATE stories SET base_state = ?, world_id = (SELECT id FROM worlds WHERE id = ?) WHERE id = ?", (json.dumps(data["base_state"]), data.get("world_id"), story_id))
            for turn in data["turns"]:
                turn_id = db.execute(
                    "INSERT INTO turns (story_id, seq, kind, active_version, created_at) VALUES (?, ?, ?, ?, ?)",
                    (story_id, turn["seq"], turn["kind"], turn["active_version"],
                     turn["versions"][0]["created_at"] or now()),
                ).lastrowid
                for idx, v in enumerate(turn["versions"]):
                    snapshot = v["state_snapshot"]
                    db.execute(
                        "INSERT INTO turn_versions (turn_id, idx, text, model, rules_mode, stopped, "
                        "state_snapshot, meta, created_at, edited_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (turn_id, idx, v["text"], v["model"], v["rules_mode"], int(v["stopped"]),
                         json.dumps(snapshot) if snapshot is not None else None,
                         json.dumps(v["meta"]) if v["meta"] is not None else None,
                         v["created_at"] or now(), v["edited_at"]),
                    )
            for s in data["rules_switches"]:
                db.execute(
                    "INSERT INTO rules_switches (story_id, after_seq, from_mode, to_mode, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (story_id, s["after_seq"], s["from_mode"], s["to_mode"], s["created_at"] or now()),
                )
            self.restore_state(db, story_id)
        return story_id
