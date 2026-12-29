"""What the narrator still knows of a story that is longer than the model can read at once.

Three things together: a short summary of every scene that is no longer shown, written once by the helper; the saved
facts and old passages that share words with what the player just wrote; and a beginning of the shown part that stays
put for many turns, because Ollama can only reuse what it has read already while the text in front doesn't change.
"""
import hashlib
import logging
import math
import re
from functools import lru_cache

from pydantic import BaseModel, Field

from .facts import ASKED_AS, COLLECTOR, EVERYONE, TO_SETTLE, Collected, Fact
from .facts import listed as numbered
from .llm import LLMError
from .meaning import Meaning, everything, of_world, pieces
from .roles import Roles
from .store import NotFound, Store
from .world import World, apply_lasting, awake_here, mentioned, plain, world_of

log = logging.getLogger("storyteller.memory")

SCENE = 2500  # tokens of story text in one summary
TRIES = 3  # times the helper is asked for a summary
CHAPTER = 6  # summaries that are drawn together once there are many
KEEP = 0.65  # how much of the room for old text is still used after a cut

SUMMARIST = """You keep the memory of a long interactive story. Retell one part of it so that the narrator can rely on it later.

- At most {words} words, in past tense and third person, in English.
- Keep what may matter again: who did what, names, places, promises, debts, deals, things given or taken, secrets, injuries, deaths and how people parted.
- Leave out mood and scenery. Add nothing that isn't in the text."""


class Summary(BaseModel):
    summary: str = Field("", description="The retelling, as plain text")


def tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / 3.2) + 8


ENGLISH = set("the and of to was were his her with that he she for from had has not on at by is it as but they who him them".split())


def foreign(text: str) -> bool:
    """Is this written in another language than English? Short texts are never sure enough."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 40 and sum(ord(c) > 0x24F for c in letters) > 0.3 * len(letters):
        return True
    found = re.findall(r"[^\W\d_]+", text.casefold())
    return len(found) >= 15 and sum(w in ENGLISH for w in found) < 0.08 * len(found)


def scenes(turns: list[dict], size: int = SCENE) -> list[tuple[int, int]]:
    """(first, end) of every finished part of the story, always the same for the same text."""
    out, first, used = [], 0, 0
    for i, turn in enumerate(turns):
        used += tokens(turn["text"])
        if used >= size and turn["kind"] in ("narrator", "opening"):  # never between an action and what came of it
            out.append((first, i + 1))
            first, used = i + 1, 0
    return out


def key_of(turns: list[dict]) -> str:
    return hashlib.sha1("\n".join(f"{t['kind']}:{t['text']}" for t in turns).encode()).hexdigest()


def begin(costs: list[int], cuts: list[int], room: int, last: int) -> int:
    """The first turn to show. It stays at `last` as long as everything after it fits."""
    total = sum(costs[last:])
    if last and total < room * KEEP / 2:  # there is much more room than before, such as with another model
        last, total = 0, sum(costs)
    if total <= room:
        return last
    start = last
    for cut in [*(c for c in cuts if c > last), None]:
        if total <= room * KEEP or cut is None or cut >= len(costs):
            break
        total -= sum(costs[start:cut])
        start = cut
    while total > room and start < len(costs) - 1:  # parts too long for this model
        total -= costs[start]
        start += 1
    return start


def chapters(keys: list[str]) -> dict[str, list[str]]:
    """{key of a chapter: its scenes}, for every full group of scenes."""
    groups = [keys[i:i + CHAPTER] for i in range(0, len(keys) - CHAPTER + 1, CHAPTER)]
    return {hashlib.sha1("+".join(g).encode()).hexdigest(): g for g in groups}


def recollect(saved: dict[str, str], keys: list[str], cap: int) -> str:
    """The story up to where it is shown. Older scenes give way to their chapter, and then go."""
    pieces = [(k, saved[k]) for k in keys if saved.get(k)]
    size = lambda: sum(tokens(t) for _, t in pieces)  # noqa: E731
    for chapter, group in chapters(keys).items():
        if size() <= cap:
            break
        if saved.get(chapter):
            at = next((i for i, (k, _) in enumerate(pieces) if k in group), 0)
            pieces = [p for p in pieces if p[0] not in group]
            pieces.insert(at, (chapter, saved[chapter]))
    while pieces and size() > cap:
        pieces.pop(0)
    return "\n".join(f"- {' '.join(t.split())}" for _, t in pieces)


# --- finding things again ---

COMMON = set("""about after again also another around asks back been before being between both came could does doing done down each even ever every from give goes going gone good
have having hello here him his into just keep know leave left like little look looks made make many more most much must never next now only open other over please quite
really right said same say says shall should show some something still such sure take tell than that their them then there these they thing things think this those through time told
took turn under until very walk want well went were what when where which while will with without would your yours yourself myself""".split())
SHORT = set("""act add ago all and any are ask bad big bit but can did end far few for get got had has her him his how its itself let lot may new nor not now off one our out own per put
ran run sat saw say see set she sit six ten the too top try two use was way who why won yes yet you i'm i'll i've don""".split())
WEAK = set("anybody anyone anything everyone everything happen happened happens long man men new nobody nothing old people place somebody someone somewhere start started thing woman women word".split())
ODD = {a: b for b, rest in {
    "bring": "brought", "break": "broke broken", "buy": "bought", "catch": "caught", "die": "died dead death dies", "fall": "fell fallen", "fight": "fought", "find": "found", "forget": "forgot forgotten",
    "freeze": "froze frozen", "hear": "heard", "hide": "hid hidden", "hold": "held", "kneel": "knelt", "lend": "lent", "lose": "lost", "meet": "met", "pay": "paid", "sell": "sold", "shoot": "shot",
    "sleep": "slept", "speak": "spoke spoken", "steal": "stole stolen", "swear": "swore sworn", "teach": "taught", "wear": "wore worn", "write": "wrote written", "man": "men", "woman": "women",
    "child": "children", "knife": "knives", "wife": "wives", "wolf": "wolves", "thief": "thieves", "eat": "ate eaten", "give": "gave given gift gifts", "bleed": "bled blood", "marry": "marriage"}.items() for a in rest.split()}
# A player rarely uses the word that is on record. These stand for each other, but count less than the word itself.
ALIKE = """owe debt repay pay settle loan borrow
promise swear oath vow pledge agree
deal bargain agree contract terms
password passphrase phrase code secret countersign word
kill murder slay die shoot stab assassin
hurt wound injure scar cut bleed bandage bite
heal healer doctor medic nurse physician surgeon cure
weapon sword blade axe hatchet knife dagger gun pistol rifle blaster bow spear mace saber
armor armour shield mail vest
money coin gold credit cash purse pouch savings
hide bury stash conceal cache
dig bury
give present
bring fetch retrieve return deliver find
trade swap exchange sell buy barter
steal thief rob robber loot
brother sister sibling family twin
husband wife spouse marry widow family
mother father parent son daughter child family uncle aunt cousin
boy girl child kid lad
leader chief boss head captain commander chieftain
guard soldier sentry watchman warden
innkeeper landlord landlady barkeep tavern inn
boat ferry ship ferryman boatman row barge
smith blacksmith forge anvil
letter note message
ring jewel necklace amulet pendant gem
horse mount mare stallion
attack ambush battle fight
friend ally
enemy foe rival
deaf hear ear
blind eye
watch clock timepiece
lie betray deceive trick
poison venom antidote
prison jail cell dungeon
escape flee
hand palm finger
job task mission quest errand
key lock unlock
map chart"""


@lru_cache(20000)
def stem(word: str) -> str:
    """A word without its ending, so that "buries" finds "bury"."""
    word = ODD.get(word, word)
    if len(word) > 4 and word.endswith(("ies", "ied")):
        word = word[:-3] + "y"
    elif len(word) > 5 and word.endswith("ing") or len(word) > 4 and word.endswith("ed"):
        word = word[:-3] if word.endswith("ing") else word[:-2]
        if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "ls":
            word = word[:-1]
    elif len(word) > 4 and word.endswith(("ses", "xes", "zes", "ches", "shes")):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    word = ODD.get(word, word)
    return (word.removesuffix("e") if len(word) > 3 else word)[:6]


FAINT = {stem(w) for w in WEAK}  # they fit nearly everything
GROUPS: dict[str, set[str]] = {}
for _row in ALIKE.splitlines():
    _stems = {stem(w) for w in _row.split()}
    for _w in _stems:
        GROUPS[_w] = GROUPS.get(_w, set()) | _stems


@lru_cache(4000)
def words(text: str) -> frozenset[str]:
    """The words that say what a text is about, without their endings."""
    return frozenset(stem(w) for w in re.findall(r"[^\W\d_]{3,}", plain(text)) if w not in COMMON and w not in SHORT)


def saved_facts(world: World) -> list[tuple[str, str]]:
    out = [(f"With {p.name}", m) for p in world.characters.values() for m in p.meetings]
    out += [(f"Why {p.name} feels that way", r) for p in world.characters.values() for r in p.relationship_reasons.splitlines() if r.strip()]
    out += [(f"At {p.name}", x) for p in world.locations.values() for x in p.past]
    return out


# --- lasting facts ---

def fact_words(fact: Fact) -> frozenset[str]:
    """Everything a fact can be found by. The everyday words the helper added are in here and nowhere else."""
    return words(" ".join([fact.text, fact.where, fact.reason, *fact.who, *fact.other_words, ASKED_AS[fact.kind]]))


def in_play(world: World, text: str, most: int = 14) -> list[str]:
    """Ids of the facts the helper needs to see to tell whether a passage adds or changes one, newest first."""
    near, about = {p.name for p in world.characters.values() if p.here}, words(text)
    out = [k for k, f in reversed(world.facts.items()) if f.live and (
        f.kind == "private" and near - {*f.known_by} or
        near & {*f.who} or any(mentioned(n, text) for n in f.who) or f.where and f.where == world.location or len(words(f.text) & about) > 1)]
    return sorted(out, key=lambda k: world.facts[k].state != "open")[:most]


def day(minutes: int) -> str:
    return f"day {minutes // 1440 + 1}"


def fact_line(world: World, fact: Fact) -> str:
    """As the narrator reads it."""
    told = fact.text.rstrip(".") if not re.search(r"[!?…\"”]$", fact.text) else fact.text
    more = [f"since {day(fact.at)}"] if fact.at and fact.state == "open" else []
    if fact.reason:
        more.append(fact.reason.rstrip("."))
    if fact.state == "open":
        more.append("still open")
    elif not fact.live:
        now = world.facts.get(fact.replaced_by)
        when = f" on {day(fact.ended)}" if fact.ended is not None else ""
        more.append(f"PAST, settled{when}" if fact.state == "settled" else f"PAST, no longer true{f'; now: {now.text}' if now else ''}")
    return f"- {told}" + (f" ({'; '.join(more)})." if more else "" if told[-1] in "!?…\"”" else ".")


UNAWARE = 4  # how many of the newest private things the narrator is reminded of while somebody is there who doesn't know them


def lasting(world: World, said: str, cap: int, player: str = "", before: str = "", telling: bool = False, knowers: bool = False) -> tuple[str, list[dict]]:
    """The facts the narrator must get right now, and for the player why each was chosen: pinned ones, open promises and debts of those present,
    and what fits the player's words. Settled ones only when they are asked about.
    `knowers`: also say who in the scene knows them."""
    near = {p.name for p in world.characters.values() if p.here and p.alive}
    picked: dict[str, str] = {k: "you pinned it" for k, f in world.facts.items() if f.pinned and f.live}
    for key, fact in reversed(world.facts.items()):
        if fact.state == "open" and fact.kind in TO_SETTLE and (there := near & {*fact.who}):
            picked.setdefault(key, f"open, and {' and '.join(sorted(there))} {'is' if len(there) == 1 else 'are'} here")
    awake = awake_here(world) if knowers else []
    unaware = [k for k, f in reversed(world.facts.items()) if f.kind == "private" and f.live and EVERYONE not in f.known_by and {*awake} - {*f.known_by}]
    for key in unaware[:UNAWARE]:
        picked.setdefault(key, "somebody here doesn't know it")
    keys = list(world.facts)
    entries = [fact_words(world.facts[k]) for k in keys]
    for _, i, hit in find(world, entries, said, player, before, telling, strict=0.5):
        fact = world.facts[keys[i]]
        if fact.live or not telling and BACK.search(said):
            picked.setdefault(keys[i], f"fits your words: {', '.join(shown_words(said, hit))}")
    lines, own, sent, used = [], [], [], 0
    for key, why in picked.items():
        line, group = fact_line(world, world.facts[key]), lines
        if awake and EVERYONE not in (known := world.facts[key].known_by):
            if not (who := [n for n in awake if n in known]):
                group = own
            elif len(who) < len(awake):
                line += f" Known here only to {' and '.join([', '.join(who[:-1]), who[-1]] if len(who) > 1 else who)}{f' and {player}' if player else ''}."
        if used + tokens(line) > cap:
            continue
        group.append(line)
        sent.append({"id": key, "kind": "fact", "name": world.facts[key].text, "why": why, "form": "full"})
        used += tokens(line)
    if own:
        lines += [f"Only {player or 'the player'} knows these; nobody else here has learned them, so nobody else mentions or hints at them:", *own]
    return "\n".join(lines), sent


def shown_words(said: str, stems) -> list[str]:
    """The player's own words behind these stems."""
    return list(dict.fromkeys(w.casefold() for w in re.findall(r"[^\W\d_]{3,}", said) if stem(w.casefold()) in stems))[:4] or ["who is meant"]


MEANT = re.compile(r"\b(he|him|his|she|her|hers|they|them|their|it|its|that|this|there)\b", re.I)
# Does the player look back or ask? Then a passage may match loosely. "I climb the ridge" needs nothing from long ago unless it fits very well.
BACK = re.compile(r"\?|\b(remember\w*|recall\w*|forg[eo]t\w*|promis\w*|owe\w*|again|back|old|earlier|before|last|ago|once|since|who|whom|whose|what|where|why|how|which|tell|told|ask|explain|report|show|thank|about|return|supposed)\b", re.I)
ENOUGH, SURE = 0.34, 0.7  # how much of what the player's words say a passage must share
CLEAR = 4.0  # and how telling the shared words must be together when the player doesn't look back
LINES = 5
BY_MEANING, MEANING_ROOM = 6, 400  # lines in all once meaning fills up, and the tokens it may fill up to


def find(world: World, has: list[frozenset[str]], said: str, player: str = "", before: str = "", telling: bool = False, strict: float = SURE) -> list[tuple[float, int, dict]]:
    """(score, number, the words it shares) of every entry that fits well enough what the player just wrote. `has`: the words of each entry.
    `before` is the newest reply: when the player only writes "ask him about it", the names in there say who is meant.
    `telling`: the player told what happens, which asks for nothing old unless it fits very well.
    `strict`: the share of the player's words an entry needs when they don't look back."""
    asked = words(said) - words(player)
    names = [p.name for p in world.characters.values()] + [p.name for p in world.locations.values()]
    called = frozenset().union(*map(words, names))
    weight = {w: 0.3 if w in FAINT else 1.0 for w in asked}
    if before and asked and not asked & called and MEANT.search(said):
        for name in names:
            if re.search(rf"\b{re.escape(name)}\b", before):
                weight |= {w: 0.4 for w in words(name) - words(player) if w not in weight}
    if not asked or not has:
        return []
    found = []
    for own in has:
        hit = {w: x for w, x in weight.items() if w in own}
        hit |= {w: x * 0.5 for w, x in weight.items() if w not in hit and GROUPS.get(w, frozenset()) & own}
        found.append(hit)
    often = {w: sum(w in f for f in found) for w in weight}
    worth = {w: math.log(1 + len(has) / max(1, often[w])) for w in weight}
    whole = sum(worth[w] * weight[w] for w in asked if often[w]) or 1
    needed = ENOUGH * whole if not telling and (asked & called or BACK.search(said)) else max(min(CLEAR, 0.87 * math.log(1 + len(has))) if strict == SURE else 0, strict * whole)
    out = []
    for i, hit in enumerate(found):
        score = sum(worth[w] * x for w, x in hit.items())
        if any(w in asked and w not in FAINT for w in hit) and len(has[i] - asked) > 1 and score >= needed:
            out.append((score, i, hit))
    return sorted(out, key=lambda x: (-x[0], -x[1]))


def recall(world: World, old: list[dict], said: str, shown: str, cap: int, player: str = "", before: str = "", telling: bool = False, known: list[str] = (), why: list[dict] | None = None, near: dict[str, float] | None = None) -> str:
    """The few saved meetings and old passages that fit best what the player just wrote, or nothing when none does.
    `known`: lasting facts the narrator gets anyway. `why`: gets an entry for each line, for the player.
    `near`: how close passages come to what the player asks. They fill what the words leave free, and always get one line."""
    if cap <= 0:
        return ""
    asked = words(said) - words(player)
    entries = [(label, " ".join(text.split()), 1.3) for label, text in saved_facts(world)]
    for turn in old:
        who = "Earlier in the story" if turn["kind"] in ("narrator", "opening") else "The player earlier"
        entries += [(who, " ".join(p.split()), 1.0 if turn["kind"] != "story" else 1.3) for p in turn["text"].splitlines() if len(p) > 20]
    has = [words(f"{label} {text}" if label.startswith(("With", "At", "Why")) else text) for label, text, _ in entries]
    usual = sum(map(len, has)) / max(1, len(has)) or 1
    ranked = [(score * entries[i][2] / (0.75 + 0.25 * len(has[i]) / usual), i) for score, i, _ in find(world, has, said, player, before, telling) if entries[i][1] not in shown]
    lines, kept, used = [], [words(x) for x in known], 0
    best = max((s for s, _ in ranked), default=0)
    for score, i in sorted(ranked, key=lambda x: (-x[0], -x[1])):
        if score < best * 0.5 or len(lines) == LINES:
            break
        label, text, _ = entries[i]
        if any(len(has[i] & k) > 0.6 * min(len(has[i]), len(k)) for k in kept):  # the same event, kept with a person and with a place
            continue
        line = f"- {label}: {around(text, asked)}"
        if used + tokens(line) > cap:
            continue
        lines.append(line)
        if why is not None:
            why.append({"id": f"recalled{len(lines)}", "kind": "memory", "name": line.removeprefix("- "), "why": f"fits your words: {', '.join(shown_words(said, has[i]))}", "form": "full"})
        kept.append(has[i])
        used += tokens(line)
    if near:
        others = [(label, " ".join(text.split())) for label, text in saved_facts(world)]
        others += [("Earlier in the story" if t["kind"] in ("narrator", "opening") else "The player earlier", p) for t in old for p in pieces(t["text"])]
        first = True
        for label, text in sorted(others, key=lambda x: -near.get(x[1], -1)):
            if len(lines) >= BY_MEANING or text not in near:
                break
            own, line = words(text), f"- {label}: {around(text, asked)}"
            if text in shown or any(text in x or own and len(own & k) > 0.6 * min(len(own), len(k)) for x, k in zip([*known, *lines], kept)):
                continue
            if used + tokens(line) > (cap if first else min(cap, MEANING_ROOM)):
                break
            first = False
            lines.append(line)
            kept.append(own)
            used += tokens(line)
            if why is not None:
                why.append({"id": f"recalled{len(lines)}", "kind": "memory", "name": line.removeprefix("- "), "why": "means something like your words", "form": "full"})
    return "\n".join(lines)


def around(text: str, asked: set[str], limit: int = 420) -> str:
    """The part of a long passage with the words looked for."""
    if len(text) <= limit:
        return text
    sentences = re.split(r"(?<=[.!?…\"”])\s+", text)
    hits = [len(words(s) & asked) for s in sentences]
    at = hits.index(max(hits))
    first = last = at
    while True:
        wider = [(a, b) for a, b in ((first, last + 1), (first - 1, last)) if a >= 0 and b < len(sentences) and len(" ".join(sentences[a:b + 1])) <= limit]
        if not wider:
            break
        first, last = wider[0]
    piece = " ".join(sentences[first:last + 1])[:limit]
    return ("… " if first else "") + piece + (" …" if last < len(sentences) - 1 else "")


# --- writing the summaries ---

class Memory:
    def __init__(self, store: Store, roles: Roles):
        self.store, self.roles = store, roles
        self._failed: dict[tuple[str, str], int] = {}  # (story, key): how often nothing usable came back
        self.meaning = Meaning(roles)
        self.collecting: dict[str, dict] = {}  # story: how far the search for lasting facts in its old parts has come

    # --- facts of a story that began before they were kept ---

    def collect_from(self, story: dict) -> None:
        """The player wants the whole story so far to be gone through. It happens in quiet moments, one part at a time."""
        self.collecting[story["id"]] = {"done": 0, "parts": len(self._parts(story)), "found": 0, "read": [], "error": ""}

    @staticmethod
    def _parts(story: dict) -> list[tuple[int, int]]:
        turns = told(story["turns"])
        parts = scenes(turns)
        first = parts[-1][1] if parts else 0
        return [*parts, *([(first, len(turns))] if first < len(turns) else [])]

    async def collect(self, story_id: str) -> None:
        job = self.collecting.get(story_id)
        while job and not job["error"] and job is self.collecting.get(story_id):
            story = self.store.get_story(story_id)
            turns = told(story["turns"])
            parts = [(key_of(turns[a:b]), a, b) for a, b in self._parts(story)]
            job["parts"] = len(parts)
            left = [p for p in parts if p[0] not in job["read"]]
            job["done"] = len(parts) - len(left)
            if not left:
                job["over"] = True
                return
            key, a, b = left[0]
            try:
                job["found"] += await self._collect_part(story, turns[a:b])
            except LLMError as exc:
                job["error"] = f"The helper model couldn't go on: {exc}"
                return
            job["read"].append(key)

    async def _collect_part(self, story: dict, turns: list[dict]) -> int:
        name = story["player"]["name"]
        text = "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{name}: {t['text']}]" for t in turns)
        now = world_of(story)
        before = World(**self.store.state_before(story["id"], turns[-1]["seq"] + 1))
        known = in_play(before, text, 20)
        found = await self.roles.ask(
            story["id"], COLLECTOR,
            f"The player's character is {name}.\nPeople: {', '.join(p.name for p in now.characters.values()) or 'none on record'}\nPlaces: {', '.join(p.name for p in now.locations.values()) or 'none on record'}\n\n"
            f"Facts on record:\n{numbered([before.facts[k] for k in known])}\n\nThe part to go through:\n{text}", Collected, 1500)
        now, added = world_of(self.store.get_story(story["id"])), 0  # the player may have changed one meanwhile
        for item in [*found.facts_changed, *found.facts_new]:
            at = next((t for t in turns if _stands_in(item.quote, t["text"])), None)
            if not at:
                continue
            there = World(**self.store.state_before(story["id"], at["seq"] + 1))
            report = Collected(facts_new=[item]) if item in found.facts_new else Collected(facts_changed=[item])
            size = {k: f.model_dump() for k, f in now.facts.items()}
            apply_lasting(now, report, [k if k in now.facts else "" for k in known], text, name, at["id"], lambda *_, **__: None, [], there.now, awake_here(there), 1)
            edited = {k: f.model_dump() for k, f in now.facts.items() if size.get(k) != f.model_dump()}
            if edited:
                added += len(now.facts) - len(size)

                def change(state: dict, seq: int, since=at["seq"], edited=edited) -> dict | None:
                    return {**state, "facts": {**(state.get("facts") or {}), **edited}} if seq >= since else None

                self.store.map_later_states(story["id"], change)
        return added

    def wanted(self, story: dict) -> list[str]:
        """Keys of the scenes and chapters to write next, oldest first. Nothing while the whole story still fits."""
        values = self.roles.values(story["id"])
        if not values["memory.summaries"]:
            return []
        turns = told(story["turns"])
        # One in another language is written again, unless the player wrote it.
        saved = {k: m for k, m in self.store.memories(story["id"]).items() if m["edited"] or m["text"] and not foreign(m["text"])}
        parts = [key_of(turns[a:b]) for a, b in scenes(turns[:-2])]  # the last reply may still be undone or told anew
        open_ = [k for k in parts if k not in saved]
        if not open_ and sum(tokens(saved[k]["text"]) for k in parts) > values["memory.budget"] * 0.7:
            open_ = [k for k in chapters(parts) if k not in saved]
        return open_

    def _long(self, story: dict) -> list[str]:
        """What the search by meaning has to know, once a story no longer fits in any case."""
        turns = told(story["turns"])[:-2]
        return everything(world_of(story), turns) if sum(tokens(t["text"]) for t in turns) > 4000 else []

    def unread(self, story: dict) -> bool:
        return self.meaning.may(story["id"]) and self.meaning.missing(self._readable(story))

    def _readable(self, story: dict) -> list[str]:
        """The cards of its world, from the first turn on, and then the passages: the last ones are read first."""
        return [*of_world(story.get("atlas")), *self._long(story)]

    async def read(self, story_id: str) -> None:
        if self.meaning.may(story_id):
            await self.meaning.learn(self._readable(self.store.get_story(story_id)))

    async def near(self, story: dict, said: str, kind: str = "do") -> tuple[dict[str, float], list[str]]:
        """Passages and ids of world cards that mean what the player writes. Who tells what happens isn't asking for anything old."""
        return await self.meaning.near(said, self._long(story) if kind != "story" else [], of_world(story.get("atlas"))) if self.meaning.may(story["id"]) else ({}, [])

    async def catch_up(self, story_id: str) -> None:
        """Writes what is missing, one after another. Can be stopped at any time. What fails waits for the next quiet moment."""
        given_up = set()
        while True:
            try:
                story = self.store.get_story(story_id)
                _, profile = await self.roles.pick("narrator", story_id)
                turns = told(story["turns"])
                if sum(tokens(t["text"]) for t in turns) < profile.num_ctx * 0.4 or not (missing := [k for k in self.wanted(story) if k not in given_up]):
                    return
                if not await self._write(story, turns, missing[0]):
                    given_up.add(missing[0])
            except NotFound:
                return
            except LLMError as exc:
                log.warning("Writing a summary failed: %s", exc)
                return
            except Exception:
                log.exception("Writing a summary failed")
                return

    async def _write(self, story: dict, turns: list[dict], key: str) -> bool:
        parts = [(key_of(turns[a:b]), a, b) for a, b in scenes(turns)]
        saved = self.store.memories(story["id"])
        who = f"The player's character is {story['player']['name']}."
        group = chapters([k for k, _, _ in parts]).get(key)
        if group:
            text, limit, level = "\n\n".join(saved[k]["text"] for k in group), 130, 2
        else:
            at = next(i for i, p in enumerate(parts) if p[0] == key)
            _, a, b = parts[at]
            text, limit, level = "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{story['player']['name']}: {t['text']}]" for t in turns[a:b]), 90, 1
            if at and (before := saved.get(parts[at - 1][0])) and not foreign(before["text"]):
                who += f"\nWhat happened just before: {before['text']}"
        asked = f"{who}\n\nThe part to retell:\n{text}"
        made = await self.roles.ask(story["id"], SUMMARIST.format(words=limit), asked, Summary, 600)
        if foreign(made.summary):
            made = await self.roles.ask(story["id"], SUMMARIST.format(words=limit), f"{asked}\n\nRetell it in English.", Summary, 600)
            if foreign(made.summary):
                made.summary = ""
        text, tried = " ".join(made.summary.split())[:1500], self._failed.get((story["id"], key), 0) + 1
        if not text and tried < TRIES:
            self._failed[story["id"], key] = tried
            return False
        self._failed.pop((story["id"], key), None)
        self.store.save_memory(story["id"], key, text or (" ".join(saved[k]["text"] for k in group)[:900] if group else in_short(turns[a:b], story["player"]["name"])), level)
        return True


def in_short(turns: list[dict], name: str) -> str:
    """What stands in for a summary the helper couldn't write: what was noted at the time, and what the player did."""
    lines = []
    for turn in turns:
        if turn["kind"] == "narrator" and turn.get("versions"):
            changes = (turn["versions"][turn["active_version"]]["meta"] or {}).get("changes") or []
            lines += [c["text"] for c in changes if isinstance(c, dict) and c.get("text") and not c.get("undone")]
        elif turn["kind"] == "story":
            lines.append(turn["text"])
        elif turn["kind"] in ("do", "say"):
            lines.append(f"{name}: {turn['text']}")
    out = ""
    for line in dict.fromkeys(" ".join(x.split())[:160] for x in lines):
        if len(out) + len(line) > 700:
            break
        out += f"{line.rstrip('.')}. "
    return out.strip() or " ".join(turns[-1]["text"].split())[:300]


def _stands_in(quote: str, text: str) -> bool:
    text = plain(text)
    return any(len(p := plain(part)) >= 6 and p in text for part in re.split(r"\.\.\.|…", quote))


def told(turns: list[dict]) -> list[dict]:
    """The turns that are story, as they are counted here."""
    from .prompts import talked_aside
    return [t for t in turns if not talked_aside(t)]


def listed(story: dict, saved: dict[str, dict], shown_from: int) -> list[dict]:
    """For the player: every summary with the part of the story it stands for."""
    turns = told(story["turns"])
    parts = {key_of(turns[a:b]): (a, b) for a, b in scenes(turns)}
    out = [{"key": k, "text": saved[k]["text"], "edited": bool(saved[k]["edited"]), "used": b <= shown_from, "begins": " ".join(turns[a]["text"].split())[:90], "level": 1} for k, (a, b) in parts.items() if k in saved]
    out += [{"key": k, "text": saved[k]["text"], "edited": bool(saved[k]["edited"]), "used": True, "begins": "", "level": 2} for k in chapters(list(parts)) if k in saved]
    return out
