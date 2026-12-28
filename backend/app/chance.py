"""Things that happen by chance. The app rolls whether and how big, the helper model says what, and the narrator tells it.

The roll comes after each finished reply, while the player reads. What waits to be told is saved with that reply's state,
so undo takes it back and a retry tells the same.
"""
import json
import math
import random
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .rules import ask_for_everything

IDEAS = json.loads((Path(__file__).parent / "event-ideas.json").read_text(encoding="utf-8"))
BIG_AGAIN = 25  # replies between two big ones
TRIES = 2  # replies that may tell it
WAITS = 3  # how often a wrong moment puts it off
ROOM = 260  # tokens the note may take
Size = Literal["small", "notable", "big"]

LEVELS = tuple((str(n), text) for n, text in enumerate((
    "Off: nothing happens by chance", *["Seldom and small"] * 3, *["Now and then, sometimes with consequences"] * 3, *["Often, and it can turn things around"] * 2, *["Very often and drastic"] * 2)))
MEANS = {"small": "a small thing that colors the scene and passes", "notable": "something that has consequences and calls for a decision", "big": "something that turns the situation around"}


class RandomEvent(BaseModel):
    """What waits to be told. Without `what`, the roll has hit, but nobody has said yet what happens."""

    id: str = ""  # of a world's event card, or of an idea
    kind: str = ""
    name: str = ""
    size: Size = "small"
    what: str = ""
    why: str = ""
    matter: str = ""  # what is behind it, see matter.py
    truth: str = ""
    ready: bool = False  # was that worked out?
    tries: int = 0
    waits: int = 0


# --- when ---


def _meta(turn: dict) -> dict:
    versions = turn.get("versions") or []
    return (versions[turn["active_version"]]["meta"] or {}) if versions else {}


def moved(meta: dict) -> bool:
    """Did this reply bring anything new: a quest, a relationship, a fight, an injury, a person or an event? A walk to another place alone is as quiet as staying."""
    roll = meta.get("roll") or {}
    if meta.get("random") or roll.get("in_fight") or roll.get("damage_taken"):
        return True
    paths = [e[0] for c in meta.get("changes") or [] if isinstance(c, dict) for e in c.get("edits") or [] if e and e[0]]
    return any(p[0] in ("quests", "happened") or "relationship" in p or p[0] == "characters" and len(p) == 2 for p in paths)


def _since(metas: list[dict], what) -> int:
    return next((i for i, m in enumerate(reversed(metas)) if what(m)), len(metas))


def chance(level: int, metas: list[dict]) -> float:
    """How likely something is now. It grows with every reply in which nothing moved."""
    if level <= 0 or len(metas) < 3 or _since(metas, lambda m: m.get("random")) <= max(2, 12 - level):
        return 0.0
    return min(0.6, level / 10 * (0.05 + 0.12 * max(0, _since(metas, moved) - 1)))


def size_for(level: int, metas: list[dict], dice: random.Random) -> Size:
    small, notable = (100, 0) if level <= 3 else (65, 35) if level <= 6 else (45, 45) if level <= 8 else (30, 45)
    n = dice.random() * 100
    size = "small" if n < small else "notable" if n < small + notable else "big"
    return "notable" if size == "big" and any((m.get("random") or {}).get("size") == "big" for m in metas[-BIG_AGAIN:]) else size


def roll(level: int, turns: list[dict], dice: random.Random) -> RandomEvent | None:
    metas = [_meta(t) for t in turns if t["kind"] == "narrator"]
    if not (odds := chance(level, metas)) or dice.random() >= odds:
        return None
    return RandomEvent(size=size_for(level, metas, dice))


# --- what ---


def candidates(world, size: str, turns: list[dict], dice: random.Random) -> list[dict]:
    """A few to choose from: events of the world that fit here, and general ideas."""
    before = [r for t in turns if t["kind"] == "narrator" and (r := _meta(t).get("random"))]
    used = {r.get("id") for r in before[-10:]}
    out: list[dict] = []
    if world._atlas:
        area, cards = world._atlas.here(world), []
        for id_ in world._atlas.by_type.get("event", {}):
            data = world._atlas.data(id_)
            if id_ in used or id_ in world.happened or data.get("day") not in (None, world.day) or data.get("location") and data["location"] not in area:
                continue
            cards.append({"id": id_, "kind": "world", "name": world._atlas.name(id_), "what": " ".join(x for x in (data.get("when") and f"When {data['when']}:", data.get("then") or world._atlas.text(id_)) if x)[:500]})
        out += dice.sample(cards, min(3, len(cards)))
    kinds = {r.get("kind") for r in before[-4:]}
    ideas = [i for i in IDEAS if i["size"] == size and i["id"] not in used and i["kind"] not in kinds] or [i for i in IDEAS if i["size"] == size]
    out += [{"id": i["id"], "kind": i["kind"], "name": "", "what": i["what"]} for i in dice.sample(ideas, min(2, len(ideas)))]
    dice.shuffle(out)
    return out


CHOOSER = """You bring chance into a story that is told to a player. The app has decided that something happens now that nobody planned. Say what.

- pick: the number of the suggestion that fits this place, these people and this moment best, or 0 for one of your own.
- what: what happens, in at most 40 words, concrete, with people and things that belong in this world. Turn the suggestion into something that can happen right here; never repeat its general words. For one of your own, take only what already exists in the story: an open promise, someone who isn't here now, or the result of something done earlier.
- why: its cause, in at most 20 words. It exists already in this world or story.
- chance_for_player: what the player's character could do about it, in at most 20 words.
- name: what to call it afterwards, two to five words.

It comes from outside or from other people. Never say what the player's character does, thinks or feels. It never kills the player's character or someone close to them, and never ends a quest or takes something important away without a chance to act. Keep to the size you are given. Nobody and nothing that is dead or gone comes back."""


# Asked apart from the choice: a model that has just thought of an attack calls the calmest scene dangerous.
MOOD = """You read the newest part of a story and say what is going on in its last passage. Answer with one word in "now":
- "danger": a fight, a threat or a chase
- "grief": mourning, shock, or someone badly hurt
- "closeness": a tender or intimate scene
- "busy": an important talk or work under way
- "calm": everything else, such as resting, eating, walking, waiting or looking around"""


class Mood(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    now: Literal["danger", "grief", "closeness", "busy", "calm"] = "busy"


def put_off(event: RandomEvent) -> RandomEvent | None:
    """Not now. After a few such moments it is dropped."""
    return event.model_copy(update={"waits": event.waits + 1}) if event.waits + 1 < WAITS else None


class Happening(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    pick: int = 0
    what: str = Field("", description="At most 40 words")
    why: str = Field("", description="At most 20 words")
    chance_for_player: str = Field("", description="At most 20 words")
    name: str = Field("", description="Two to five words")


def question(size: str, options: list[dict], about: str, recent: str) -> str:
    listed = "\n".join(f"{n}. {o['name'] + ': ' if o['name'] else ''}{o['what']}" for n, o in enumerate(options, 1))
    return f"{about}\n\nSize: {size}, {MEANS[size]}\n\nSuggestions:\n{listed}\n\nThe end of the story:\n{recent}"


def settle(event: RandomEvent, answer: Happening, options: list[dict], acts) -> RandomEvent | None:
    """The event with its words, or None when it is dropped. `acts` tells whether a text has the player's character act."""
    what, why = (" ".join(x.split()) for x in (answer.what, answer.why))
    if len(what) < 10 or len(what) > 600 or acts(what) or not answer.chance_for_player.strip():
        return None
    chosen = options[answer.pick - 1] if 0 < answer.pick <= len(options) else {"id": "own", "kind": "own", "name": ""}
    name = chosen["name"] or " ".join(answer.name.split())[:60] or " ".join(what.split()[:6])
    return event.model_copy(update={"id": chosen["id"], "kind": chosen["kind"], "name": name.rstrip("."), "what": what, "why": why[:200]})


# --- telling it ---

NOTE = """[For you only: with this reply something happens that nobody here planned: {what} Cause: {why} It is {size}. First tell what the player's words lead to. Then let this happen, in the way of this world. Stop where {player} can react, and don't decide what they do. {again}If their action makes it impossible, leave it out and don't mention it.]"""


def note(event: RandomEvent, player: str) -> str:
    from .matter import behind  # it needs the world, and the world needs this file
    dot = lambda text: text.rstrip(". ") + "."  # noqa: E731
    return NOTE.format(what=dot(event.what), why=dot(event.why or "chance") + behind(event), size=MEANS[event.size], player=player, again="If it has already been told, go on from there. " if event.tries else "")


COMMON = set("about after again against along another around because before behind being between could every everyone first from have here into itself just later more near nobody nothing other over player should some somebody someone something still suddenly than that their them then there these they this those through under until very were what when where which while will with without would your".split())


def _telling(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[^\W\d_]{4,}", text.casefold()) if w not in COMMON}


def was_told(event: RandomEvent, text: str, known: str = "") -> bool:
    """Does the reply have enough of its words? The narrator may leave an event out. `known`: the reply before, what the player wrote and the
    names on record. Their words say nothing, because they would be there anyway."""
    words = _telling(event.what)
    if new := words - _telling(known):
        words = new
    return len(words & _telling(text)) >= min(len(words), max(2, math.ceil(len(words) / 4)))


# --- what a failed roll told ---

SPOKEN = re.compile(r'“[^“”]+”|„[^„“”]+[“”]|»[^»«]+«|«[^«»]+»|"[^"\n]+"')


def failed(roll: dict | None) -> bool:
    """Did something the player tried go wrong, outside a fight?"""
    if not roll or roll.get("in_fight") or roll.get("against") or (roll.get("plan") or {}).get("foes") or roll.get("standing"):
        return False
    return "failure" in str(roll.get("outcome", "")) or any((e.get("roll") or {}).get("ok") is False for e in roll.get("events") or [] if isinstance(e, dict))


def told_of_failure(roll: dict | None, text: str) -> str:
    """The sentences of a reply that say how a roll failed. They are bad luck or poor skill, and nothing is behind them. What people say doesn't count."""
    if not failed(roll):
        return ""
    from .memory import words  # it needs the world, and the world needs this file
    tried = words(" ".join([str(roll.get("skill", "")), *(str(e.get("text", "")) for e in roll.get("events") or [] if isinstance(e, dict))]))
    out: list[str] = []
    for part in text.split("\n"):
        after = 0
        for s in re.split(r"(?<=[.!?])\s+", SPOKEN.sub(" ", part).strip()):
            if s and (after or words(s) & tried):
                out.append(s)
                after = 4 if words(s) & tried else after - 1  # what follows tells more of the same
    if not out:
        out = [s for s in re.split(r"(?<=[.!?])\s+", SPOKEN.sub(" ", text).strip()) if s][:2]
    return " ".join([*out, *(str(e.get("text", "")) for e in roll.get("events") or [] if isinstance(e, dict))])


def failures(turns: list[dict], last: int = 6) -> str:
    """The same for the newest replies."""
    return " ".join(x for t in [t for t in turns if t["kind"] == "narrator"][-last:] if (x := told_of_failure(_meta(t).get("roll"), t["text"])))


def rests_on(text: str, unlucky: str, names: list[str]) -> bool:
    """Is this about how a roll failed? Names prove nothing."""
    if not unlucky:
        return False
    from .memory import words
    about = words(text) - words(" ".join(names))
    return (shared := len(about & words(unlucky))) >= 3 or shared >= max(2, len(about) * 0.3)
