"""Character and location cards as the game's memory.

`brief` decides which cards the models get for a turn. `CardMaker` fills in a new character's card in the
background, and always gives way to the story.
"""
import asyncio
import logging
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import bonds, clothes, matter, party, restrictions, unshared
from .llm import LLMError
from .memory import Memory, words
from .roles import Roles, StructuredError
from .rules import NpcStats, Threat, ask_for_everything
from .speech import lines_of
from .store import Invalid, NotFound, Store
from .world import DEVELOP_AFTER, Earlier, Person, PlayerDetails, Place, Situation, World, health_word, held, plain, tied_to, world_of

log = logging.getLogger("storyteller.cards")

CARD_CAP = 450  # tokens for one full card
COMPACT_CAP = 110
EARLIER = 6  # texts before the newest input and reply whose names still count: three rounds
NAME_FILLER = {"the", "and", "for", "from", "with", "near", "old", "new", "north", "south", "east", "west", "upper", "lower"}


@dataclass
class Brief:
    text: str
    sent: list[dict] = field(default_factory=list)  # which cards, for the player to look up
    lore: int = 0  # tokens of it that are world knowledge


def tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / 3.2)


def mentions(person: Person, text: str) -> bool:
    """Is this person named in the (plain) text? First names and aliases count, roles such as "guard" don't."""
    names = [plain(n) for n in (person.name, *person.aliases)]
    first = plain(person.name).split()[:1]
    if person.name[:1].isupper() and first and len(first[0]) > 2 and first[0] not in NAME_FILLER:
        names.append(first[0])
    return any(n and re.search(rf"\b{re.escape(n)}\b", text) for n in names)


def heading_for(place: Place, text: str) -> bool:
    words = {w for w in plain(place.name).split() if len(w) > 2 and w not in NAME_FILLER}
    return bool(words & set(text.split()))


def person_card(person: Person, world: World, cap: int, player: str = "the player", limits: tuple[int, int] = (50, 4), text: str = "") -> str:
    """The state always goes in, whatever the cap; the rest is added in order of importance while it fits.
    `text`: what was just written and told, in plain words, to see which connections matter."""
    where = "here" if person.here else f"last seen at {person.location}" if person.location else "elsewhere"
    told_only = world.rules_mode == "none"  # then their conditions say how they are
    state = "DEAD" if not person.alive else person.health if not told_only else "" if person.conditions else "well"
    line = f"- {person.name} ({where}): {state}"
    stats = world.stats_of(person)
    if states := list(dict.fromkeys([*person.conditions, *(going_on(stats.effects) if stats else [])])):
        line += f"{', ' if state else ''}{', '.join(states)}"
    if person.wears:  # before anything the cap could cut
        line += f". Wears now: {person.wears}"
    if bonds.on(world):
        line += "." + (bonds.line(world, person, player) if person.alive else "")
    else:
        line += f". Feelings about the player {person.relationship:+d} of 100."
    if place := party.standing(world, person, player, limits):
        line += f" {place}"
    near, others = ties_now(person, world, text)
    parts = [
        ("Role", person.role), *(("Connections that matter now" if i == 0 else "And", t) for i, t in enumerate(near)), ("Race", person.race), ("Sex", person.sex), ("Age", str(person.age or "")), ("About", person.about),
        ("Last met", " / ".join(person.meetings[-3:])),
        ("Secret the player has found out" if person.secrets_known
         else "SECRET, not known to others. They may tell the player whatever their open quest already says; never state the rest outright" if in_quest(person, world)
         else "SECRET, unknown to the player; never state it outright", person.secrets),
        ("Why they feel so", " / ".join(person.relationship_reasons.splitlines()[-3:])),
        ("Usual clothes", "" if person.wears else person.usual_clothes), (clothes.looks_label(person), person.looks), ("Personality", person.personality),
        ("Way of speaking (the manner only; never use or repeat the sample lines)", person.speech if person.here and person.alive else ""), ("Goals", person.goals),
        ("Has", ", ".join(held(i) for i in person.inventory.values())), ("Faction", person.faction),
        *(("Also connected" if i == 0 else "And", t) for i, t in enumerate(others)),  # last, because some people know everybody
    ]
    for label, value in parts:
        value = " ".join(value.split())
        if not value:
            continue
        extra = f" {label}: {value if len(value) <= 320 else value[:320].rsplit(' ', 1)[0] + '…'}."
        if tokens(line + extra) <= cap:
            line += extra
    return line


def in_quest(person: Person, world: World) -> bool:
    """Does the quest this person gives speak openly of what their secret is about? Then forbidding all of it would make them lie about their own request."""
    if not person.secrets:
        return False
    about = words(person.secrets) - words(" ".join([person.name, *person.aliases]))
    for q in world.quests.values():
        if q.status in ("available", "active") and q.giver == person.name:
            told = f"{q.name} {q.objective} {q.matter}" + (f" {world._atlas.open_text(q.world_card)}" if world._atlas and q.world_card in world._atlas.cards else "")
            if len(about & words(told)) > 1:
                return True
    return False


def clothes_now(world: World, player_name: str) -> str:
    """For the helper that follows the story: a change starts from what they have on."""
    known = [(player_name, world.player), *((p.name, p) for p in world.characters.values() if p.here and p.alive)]
    lines = [f"- {name}: {on}" for name, card in known if (on := clothes.worn(card))]
    return "Clothes on record:\n" + "\n".join(lines) + "\n" if lines else ""


def looks_now(world: World, player_name: str, told: str) -> str:
    """The same for the body, as far as it isn't in what is `told` already."""
    known = [(player_name, world.player), *((p.name, p) for p in world.characters.values() if p.here and p.alive)]
    lines = [f"- {name}: {card.looks[:400]}" for name, card in known if card.looks and card.looks not in told]
    return "Looks on record:\n" + "\n".join(lines) + "\n" if lines else ""


def ties_now(person: Person, world: World, text: str = "") -> tuple[list[str], list[str]]:
    """Connections to people who are here and then to those just named, and all the others."""
    here = {p.name for p in world.characters.values() if p.here}
    gone = {p.name for p in world.characters.values() if not p.alive}
    named = lambda t: f" {plain(tied_to(t))} " in f" {text} " or any(p.name == tied_to(t) and mentions(p, text) for p in world.characters.values())  # noqa: E731
    first = [t for t in person.ties if tied_to(t) in here]
    second = [t for t in person.ties if t not in first and named(t)] if text else []
    said = lambda ties: [f"{t} (dead)" if tied_to(t) in gone else t for t in ties]  # noqa: E731
    return said([*first, *second]), said([t for t in person.ties if t not in first and t not in second])


def _wounds(world: World, foe: dict) -> str:
    """Of an enemy in the fight; those with a card keep their numbers there."""
    person = world.characters.get(foe.get("person", ""))
    stats = world.stats_of(person) if person else NpcStats(**foe["stats"])
    return ", ".join([health_word(stats), *going_on(stats.effects)]) if stats else "unhurt"


def going_on(effects: list[dict]) -> list[str]:
    """Conditions and spells someone is under, as words."""
    return list(dict.fromkeys(n for e in effects if not e.get("hidden") for n in (e.get("conditions") or [e["name"].lower()])))


def place_card(place: Place, now: bool, cap: int) -> str:
    line = f"{'The place, now' if now else 'Known place, as last seen'}: {place.name}."
    shown = ("description", "terrain", "weather", "temperature", "light", "hazards", "things", "happening")
    parts = [(k.capitalize(), getattr(place, k)) for k in shown]
    parts += [("Leads to", ", ".join(place.connections)), ("Happened there earlier", " / ".join(place.past[-5:]))]
    for label, value in parts:
        if value and tokens(line + value) + 8 <= cap:
            line += f" {label}: {value.rstrip('.')}."
    return line


def brief(world: World, player_name: str, said: str, told: str, budget: int, limits: tuple[int, int] = (50, 4), lore: int = 1500, spoken_to: tuple[str, ...] = (), absent: bool = True, fits: list[str] = (), earlier: list[str] = ()) -> Brief:
    """Everything the models should know right now.

    `said` is the player's newest input, `told` the newest story text. Cards go to people who are here, named
    in either, or at a place the player names, and to the party always; everyone else gets one line in an index.
    `lore` is the room for what else the shared world knows about all this. Without `absent`, people who aren't here get the short form.
    """
    written = said, told
    said, told = plain(said), plain(told)
    sheet = world.current_sheet
    out, sent = Brief(""), []
    lines = [f"Time: {world.clock()}. Place: {world.location or 'not recorded yet'}."]
    going = [(k, p) for k, p in world.locations.items() if p.name != world.location and heading_for(p, said)]
    for key, place in world.locations.items():
        if place is world.place:
            lines.append(place_card(place, True, CARD_CAP))
            sent.append({"id": key, "kind": "location", "name": place.name, "why": "you are there", "form": "full"})
    for key, place in going[:3]:
        lines.append(place_card(place, False, CARD_CAP // 2))
        sent.append({"id": key, "kind": "location", "name": place.name, "why": "you named it", "form": "full"})

    label, on = clothes.told(world.player)
    own = [f"{label}: {on}"] if on else []
    hidden = f"SECRET of {player_name}. The others don't know it, don't hint at it and don't act on it, except whoever it says knows it or the story shows learning it"
    own += [f"{clothes.looks_label(world.player) if k == 'looks' else hidden if k == 'secrets' else k}: {v}" for k, v in world.player.model_dump(exclude={"hue", "voice", "earlier", "usual_clothes", "wears", "clothes_apart"}).items() if v]
    lines.append(f"{player_name}, the player's character: {sheet.summary()}" + (" " + ". ".join(own) if own else ""))
    if world.fight_round:
        foes = [f"{f['name']} ({_wounds(world, f)})" for f in world.fight.get("foes", [])]
        lines.append(f"A fight is going on, round {world.fight_round}." + (f" Fighting against the player: {', '.join(foes)}." if foes else ""))
    items = ", ".join(held(i) for i in world.inventory.values())
    lines.append(f"Carries: {items or 'nothing noted'}. Money: {world.money} coins.")
    if bonds.on(world) and (today := bonds.life_line(world)):
        lines.append(today)

    names_there = {p.name for _, p in going}
    chosen: list[tuple[str, Person, str]] = []
    for key, person in world.characters.items():
        why = ("you spoke to them" if key in spoken_to else "in your party" if person.companion and person.alive else "in the scene" if person.here else "you named them" if mentions(person, said)
               else "at the place you named" if person.location in names_there
               else "came up in the story" if mentions(person, told) else "")
        if why:
            chosen.append((key, person, why))
    chosen.sort(key=lambda c: (c[0] not in spoken_to, not (c[1].companion and c[1].alive), not c[1].here))
    room = max(0, budget - tokens("\n".join(lines)))
    brief_ones = {k for k, p, _ in chosen if not absent and k not in spoken_to and not p.here and not (p.companion and p.alive)}
    share = room // max(1, len(chosen))
    form = "full" if share >= 2 * COMPACT_CAP else "short"
    cap = min(CARD_CAP, share) if form == "full" else COMPACT_CAP
    if chosen:
        if party.members(world):
            lines.append(party.PLAYING)
        lines.append("People whose cards matter now:")
    for key, person, why in chosen:
        whole = key in spoken_to
        lines.append(person_card(person, world, CARD_CAP if whole else COMPACT_CAP if key in brief_ones else cap, player_name, limits, f"{said} {told}"))
        sent.append({"id": key, "kind": "character", "name": person.name, "why": why, "form": "full" if whole else "short" if key in brief_ones else form})

    skip = {key for key, _, _ in chosen}
    index = []
    for key, person in reversed(world.characters.items()):  # newest first
        if key in skip:
            continue
        line = ", ".join(x for x in (person.name, person.role, "dead" if not person.alive else person.health
                                     if person.health != "unhurt" else "", person.location and f"at {person.location}") if x)
        if tokens("\n".join([*lines, *index, line])) > budget and len(index) >= 5:
            break
        index.append(line)
    if index:
        lines.append("Others the player has met: " + "; ".join(index) + ".")

    quests = [f"{q.name} ({matter.still_to_do(q)})" if q.objective else q.name for q in world.quests.values() if q.status == "active"]
    if quests:
        lines.append("Open quests: " + "; ".join(quests))
    offers = [f"{q.name}{f' from {q.giver}' if q.giver else ''}" + (f" ({about})" if (about := "; ".join(x for x in (q.objective, q.reward and f"reward: {q.reward}") if x)) else "")
              for q in world.quests.values() if q.status == "available"]
    if offers:
        lines.append("Asked of the player, who hasn't answered yet: " + "; ".join(offers))
    if about := matter.for_narrator(matter.explained(world, said, told)):
        lines.append(about)
    if world.factions:
        lines.append("Factions: " + "; ".join(f"{f.name} ({f.standing:+d})" for f in world.factions.values()))
    if world._atlas and lore > 0:
        text, more = world._atlas.knowledge(world, said, told, lore, written, fits, earlier)
        if text:
            lines.append("What the world holds around here (background; use it when it fits, and never list it):\n" + text)
            out.lore = tokens(lines[-1])
            sent += more
    out.text, out.sent = "\n".join(lines), sent
    return out


def story_brief(story: dict, world: World, budget: int, limits: tuple[int, int] = (50, 4), lore: int = 1500, absent: bool = True) -> Brief:
    """For a story whose last turn is the player's newest input, or the narrator's newest reply."""
    turns = story["turns"]
    said = turns[-1]["text"] if turns and turns[-1]["kind"] in ("do", "say", "story") else ""
    told = next((t["text"] for t in reversed(turns) if t["kind"] in ("narrator", "opening")), "")
    newest = next((i for i in range(len(turns) - 1, -1, -1) if turns[i]["kind"] in ("narrator", "opening")), 0)
    earlier = [t["text"] for t in reversed(turns[:newest])][:EARLIER] if story.get("atlas") else []
    return brief(world, story["player"]["name"], said, told, budget, limits, lore, tuple(x["to"] for x in lines_of(turns[-1])) if said else (), absent, story.get("fits") or (), earlier)


def setting(story: dict) -> str:
    """The world in a few lines, for the helper's small jobs."""
    atlas = story.get("atlas")
    return "\n".join(x for x in (f"{atlas.head['name']}. {atlas.head['summary']}" if atlas else "", story["world"].strip()) if x)


# --- filling in new cards ---

CARD_WRITER = """You write the card of a character in an interactive story, for the narrator to play them consistently.

- Keep everything the story and the card already say about them, above all their race and sex. Where it is silent, invent fitting, concrete details.
- One or two short sentences per field.
- Leave secrets empty unless the story already shows that they hide something. Never invent a mystery, a relative or a link to another character. If the story says how two people are related, keep exactly that.
- threat: how dangerous they would be in a fight.
- Write in English."""


SPEECH = "How they speak, in one sentence: rhythm, choice of words, a habit. Then one or two short sample lines in quotation marks. At most 45 words"


class CardIdea(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    role: str = Field("", description="Occupation or place in the story, in a few words")
    race: str = Field("", description="Race or species in one or two words, such as human or drow")
    sex: str = Field("", description="female, male or another word that fits")
    looks: str = Field("", description="The body only: sex, race, age, build, skin, hair, face. Never clothes, a pose or a mood")
    usual_clothes: str = Field("", description="What they normally wear, as the story shows it or as fits them, at most 25 words")
    personality: str = ""
    speech: str = Field("", description=SPEECH)
    goals: str = ""
    secrets: str = ""
    age: Annotated[int, Field(ge=0)] = Field(30, description="Age in years, as the story shows or suggests it")
    objects_to: list[str] = Field([], description="Two things a leader could do that go against who they are, in a few words each")
    leaves_over: str = Field("", description="The one act of a leader they would never forgive, in a few words")
    threat: Threat = ""


SOCIAL = "\n" + restrictions.OPEN_TO_RULE + """
- likes, dislikes, lines: what wins this person over, what puts them off, and what nobody may do to them. Two each, in a few words, such as honest talk, being laughed at in public, decisions made for them."""


class SocialIdea(CardIdea):
    """With bonds, a card also says what someone is like in friendship and love."""

    family: bool = Field(False, description=restrictions.FAMILY_FIELD)
    open_to: Literal["friendship", "romance"] = "friendship"
    drawn_to: str = Field("", description="Who they could fall for, in plain words, such as women or anyone. Empty when open to friendship only")
    likes: list[str] = []
    dislikes: list[str] = []
    lines: list[str] = []


DEVELOPER = """You keep the card of a character in an interactive story up to date, so that they grow with what happens.

- Return every field whole. Keep what still holds word for word, and change or add only what the story has shown since.
- Their race, sex and age never change, and looks only when the story changed their body or showed more of it. Clothes never go into looks. The looks on the card are up to date: what they no longer mention, such as a beard since shaved off, is gone.
- usual_clothes: change them only when this person has taken up new habits, such as a new uniform. What they put on for an occasion or have on right now is kept elsewhere.
- personality and goals: how this person has come to act and what they want now, also towards the player's character.
- about: only what this person has said or shown to the player's character, and how things stand between the two. Not what others think or know, nothing secret, no list of events.
- Drop what no longer matters, so that a card never grows long.
- Write in English."""


class Developed(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    role: str = Field("", description="Occupation or place in the story, in a few words")
    looks: str = Field("", description="The body only. Never clothes, a pose or a mood")
    usual_clothes: str = Field("", description="What they normally wear, at most 25 words")
    personality: str = ""
    goals: str = ""
    about: str = ""


SPLIT_AT_ONCE = 4  # old cards after one reply


def splits_itself(person: dict) -> bool:
    """A card from the time when looks and clothes were one text. One that is still being written waits for that."""
    if person.get("clothes_apart") or not person.get("looks") or person.get("card") == "pending" or not restrictions.GARMENT.search(person["looks"]):
        return False
    return "looks" not in (person.get("own") or []) and not (person.get("edited") and not person.get("own") and not person.get("merged"))


def due(person: dict) -> bool:
    """Has enough happened since this card was last written? Important people are due often, passers-by never."""
    done, had = person.get("developed", 0), max(person.get("dealings", 0), len(person.get("meetings") or []))
    by_hand = person.get("edited") and not person.get("own") and not person.get("merged")  # by an older version, which kept no list
    return person.get("card") == "" and person.get("alive", True) and not by_hand and had - done >= DEVELOP_AFTER


def whole_sentences(text: str, limit: int = 600) -> str:
    """Models like to go on. What is over the limit goes, up to the end of a sentence."""
    if len(text) <= limit:
        return text
    cut = max(text.rfind(end, 0, limit) for end in (". ", "! ", "? ", "; "))
    return text[:cut + 1].rstrip(";") if cut > 0 else text[:limit].rsplit(" ", 1)[0] + "…"


def develop(world: World, key: str, idea: dict) -> bool:
    person = world.characters.get(key)
    if not person or person.dealings < idea["dealings"] or person.developed >= idea["dealings"]:
        return False
    for name in Developed.model_fields:
        if name in ("looks", "usual_clothes") and clothes.mixed(person):
            continue  # their clothes are still in the looks and would get lost
        if name == "looks" and (idea.get("looks_before", person.looks) != person.looks or clothes.content(idea[name]) & (clothes.content(person.looks_gone) - clothes.content(person.looks))):
            continue  # the story has changed them meanwhile, or this brings back what it ended
        if idea[name].strip() and name not in person.own:
            setattr(person, name, whole_sentences(idea[name].strip()))
    if restrictions.GARMENT.search(person.looks) and idea["looks"].strip() and "looks" not in person.own and person.clothes_apart == "yes":
        person.clothes_apart = ""  # models put clothes there all the same, so they are taken out again
    person.developed = idea["dealings"]
    return True


def fill(world: World, key: str, idea: dict | None) -> bool:
    """Fill the gaps of a card that is waiting. Never replaces what is already there."""
    person = world.characters.get(key)
    if not person or person.card != "pending":
        return False
    if idea is None:
        person.card = "failed"
        return True
    written = not person.looks
    for name in ("race", "sex", "role", "looks", "usual_clothes", "personality", "speech", "goals", "secrets"):
        if name == "usual_clothes" and clothes.mixed(person):
            continue
        if not getattr(person, name) and name not in person.own and not (name in ("looks", "usual_clothes") and person.world_card):  # left out on purpose there
            setattr(person, name, idea.get(name, "").strip() if name != "speech" else whole_sentences(" ".join(idea.get(name, "").split()), 320))
    if written:  # else the clothes may still be in it
        person.clothes_apart = "" if restrictions.GARMENT.search(person.looks) else "yes"
    if not (idea.get("known") and "open_to" in idea):  # only what they are like was missing
        person.developed = person.dealings
    person.age = person.age if person.age is not None else idea.get("age")
    if person.social is None and "open_to" in idea:
        few = lambda name: [t for x in idea[name] if (t := " ".join(x.split())[:80])][:3]  # noqa: E731
        person.social = bonds.Social(open_to=idea["open_to"] if restrictions.is_adult(person.age) and not idea["family"] else "friendship", drawn_to=idea["drawn_to"][:80], family=idea["family"],
                                     likes=few("likes"), dislikes=few("dislikes"), lines=few("lines"))
    terms = person.party
    terms.objects_to = terms.objects_to or [t for x in idea.get("objects_to", []) if (t := " ".join(x.split())[:120])][:3]
    terms.leaves_over = terms.leaves_over or " ".join(idea.get("leaves_over", "").split())[:120]
    world.give_stats(person, idea["threat"])
    person.card = ""
    return True


# --- one part again, because the player asked for it ---

PARTS = {
    "looks": "The body only: build, skin, hair, face, scars. Never clothes, a pose or a mood.",
    "usual_clothes": "What they normally wear, from head to foot, at most 25 words. Only clothes and jewelry.",
    "wears": "What they have on right now, from head to foot, at most 25 words. It fits what the newest story text says about it.",
    "personality": "How they act, speak and treat others, with a strength and a weakness that show in play.",
    "speech": "How they speak: rhythm, choice of words and habits in one sentence, then one or two short sample lines in quotation marks. At most 45 words.",
    "goals": "What they want and why, near and far, so concrete that it can lead to scenes.",
    "secrets": "Something they hide, why they hide it, and what would happen if it came out. The player asked for a secret, so always write one, "
               "even if the story hasn't shown any. It must explain or fit what has happened and contradict nothing.",
}
MIXED_LOOKS = "Lasting appearance and usual clothing: build, skin, hair, face, what they wear. Not a pose or mood."  # until such a card is split
PART_WRITER = """You write one part of a character's card in an interactive story again, because the player wants a different one.

- Write only the part you are asked for, in one to three short sentences, without its heading.
- It must really differ from the old text, and still fit the story and everything else on the card. Nothing that has happened may become untrue.
- Race, sex and age never change.
- Write in English."""
KEEP = 6


class Part(BaseModel):
    text: str

    @field_validator("text")
    @classmethod
    def something(cls, value: str) -> str:
        value = " ".join(value.split())
        if value.strip(" .-").casefold() in ("", "none", "empty", "unknown", "n/a"):
            raise ValueError("the text is empty; write the part")
        return whole_sentences(value)


VOICES = """You decide how characters in an interactive story speak, so that each can be told from the others by their words alone.

- speech: in one sentence their rhythm, choice of words and one habit, as their origin, work, age and temper suggest. Then one or two short sample lines in quotation marks, which only they would say. At most 45 words.
- Follow what they have already said in the story. Someone who can't speak: how they make themselves understood.
- No two of them sound alike. No phonetic spelling, no dialect that is hard to read, no catchphrase they would say every time.
- Write in English."""
VOICES_AT_ONCE = 4  # people after one reply


class Voice(BaseModel):
    name: str
    speech: str


class Voices(BaseModel):
    people: list[Voice]


def voiceless(person: dict) -> bool:
    """Somebody in the scene whose card is ready but says nothing about how they speak: from a world, or from before there was such a part."""
    return bool(person.get("here")) and person.get("alive", True) and person.get("card") == "" and not person.get("speech") and "speech" not in (person.get("own") or []) \
        and bool(person.get("world_card") or person.get("dealings") or person.get("meetings"))


def give_voice(world: World, key: str, text: str) -> bool:
    """Never in place of what is there or what the player took away."""
    person = world.characters.get(key)
    if not person or person.speech or "speech" in person.own or not text:
        return False
    person.speech = text
    return True


def card_of(world: World, key: str) -> Person | PlayerDetails:
    if key == "player":
        return world.player
    if key not in world.characters:
        raise NotFound("That character no longer exists.")
    return world.characters[key]


def rewrite(world: World, key: str, part: str, text: str, id_: str) -> bool:
    """Puts the new text on the card and keeps the old one. Doing it twice changes nothing."""
    try:
        card = card_of(world, key)
    except NotFound:
        return False
    kept = card.earlier.setdefault(part, [])
    if any(e.id == id_ for e in kept):
        return False
    own = getattr(card, "own", [])
    known = part == "secrets" and getattr(card, "secrets_known", False)
    kept.append(Earlier(id=id_, text=getattr(card, part), own=part in own, known=known))
    if len(kept) > KEEP:  # what the player wrote goes last
        kept.remove(next((e for e in kept[:-1] if not e.own), kept[0]))
    setattr(card, part, text)
    if part == "looks" and card.clothes_apart == "failed":
        card.clothes_apart = ""  # a new text, a new try
    if part in own:
        own.remove(part)
    if known:
        card.secrets_known = False  # nobody has found out the new one
    return True


def put_back(world: World, key: str, part: str) -> bool:
    try:
        card = card_of(world, key)
    except NotFound:
        return False
    if not card.earlier.get(part):
        return False
    old = card.earlier[part].pop()
    setattr(card, part, old.text)
    if part == "looks" and restrictions.GARMENT.search(old.text):  # from before its clothes were taken out
        card.clothes_apart = ""
    if isinstance(card, Person):
        if old.own and part not in card.own:
            card.own.append(part)
        if part == "secrets":
            card.secrets_known = old.known
    return True


def settle(world: World, key: str, id_: str, text: tuple[str, str], anew: bool = False, old: str = "") -> bool:
    """Never replaces what is there, unless the player asked for it."""
    if key == "brought_up":
        if not world.brought_up or any(s.id == id_ for s in world.situations):
            return False
        matter.add_thread(world, Situation(id=id_, kind="own", name=world.brought_up.pop(0), matter=text[0], truth=text[1], at=world._replies))
        return True
    if key == "situation":
        if any(s.id == id_ for s in world.situations) or matter.current(world) and not (world.left_behind or anew):
            return False
        if anew and matter.current(world):  # in the place of the one that was asked for, and only where that is
            if all(s.id != old for s in world.situations):
                return False
            world.situations = [Situation(id=id_, matter=text[0], truth=text[1]) if s.id == old else s for s in world.situations]
            return True
        world.situations = [*world.situations, Situation(id=id_, matter=text[0], truth=text[1], at=world._replies)][-6:]
        world.left_behind = False
        return True
    quest = world.quests.get(key)
    if not quest or quest.matter.strip() and not anew or (quest.matter, quest.truth) == text:
        return False
    quest.matter, quest.truth, quest.told = *text, []
    return True


def fact_sources(story: dict, world: World, quest, key: str) -> str:
    """All there is to go by when the facts of a story are worked out."""
    atlas, player = world._atlas, story["player"]
    looks = " ".join(x for x in (player["description"], world.player.personality) if x)[:900]
    lines = [f"World: {setting(story)[:3000]}", f"Tone: {story['tone'] or 'not given'}{restrictions.in_plans(story['values']) if story.get('values') else ''}", f"The player's character: {player['name']}. {looks}"]
    if atlas:
        card = f"{atlas.text(quest.world_card, 900)}\n" if quest and quest.world_card in atlas.cards else ""
        if about := (card + atlas.truths(world)).strip():
            lines.append(f"What the world says, which is true:\n{about}")
    if quest:
        lines.append(f"The quest: {quest.name}. What is to be done: {quest.objective or 'not said yet'}. Asked by: {quest.giver or 'nobody'}. Reward: {quest.reward or 'none'}.")
    others = [m for m in matter.settled(world) if m is not quest and not (key == "situation" and not world.left_behind and m is matter.current(world))][:4]
    if others:
        lines.append("Settled already. It stays true, and yours has to fit it:\n" + "\n".join(f"- {m.name or 'The situation'}: {matter.as_read(m.matter, m.truth)}" for m in others))
    if apart := unshared.for_facts(world):
        lines.append(apart)
    if key == "brought_up":
        lines.append("The new matter was told as it stands in the story. Keep every word of that, and explain only what is behind it.")
    elif world.left_behind and not quest:
        lines.append("The player has turned away from what is settled already. That goes on without them. Yours is about what they have turned to.")
    people = [p for p in world.characters.values() if quest and p.name in (quest.giver, *quest.people) or p.here][:6]
    if people:
        lines.append("People:\n" + "\n".join("- " + ". ".join(x.rstrip(".") for x in (p.name, p.role, p.about[:400], p.goals and f"Wants: {p.goals[:200]}", p.secrets and f"Secret: {p.secrets[:300]}") if x) for p in people))
    lines.append(f"Place: {world.location or 'not said'}. Other places: {', '.join(p.name for p in list(world.locations.values())[-10:]) or 'none'}")
    told = story["turns"][-8:]
    if told and told[-1]["kind"] == "do" and any(t["kind"] in ("narrator", "opening") for t in told):
        told = told[:-1]  # they are only about to try it, and the dice haven't said yet what becomes of it
    lines.append("The story so far:\n" + "\n\n".join(t["text"] for t in told)[-5000:])
    return "\n\n".join(lines)


LONGEST_WAIT = 300  # seconds the first reply waits for the facts


class CardMaker:
    def __init__(self, store: Store, roles: Roles):
        self.store, self.roles = store, roles
        self._tasks: dict[str, asyncio.Task] = {}
        # Kept so that a turn that was already being written can't bring back the unfinished card.
        self._ideas: dict[tuple[str, str], dict | None] = {}
        self._developed: dict[tuple[str, str], dict] = {}
        self._rewritten: dict[tuple[str, str, str], tuple[str, str]] = {}  # the text and its id
        self._split: dict[tuple[str, str], dict] = {}
        self._voices: dict[tuple[str, str], str] = {}  # empty: asked for once without an answer
        self._matters: dict[tuple[str, str], dict] = {}  # the facts of a quest or a situation: how far the text has come. Over without a text: asked for without an answer
        self._reminders: dict[tuple[str, str], list[str]] = {}  # by the mark of the text
        self._private: dict[str, list] = {}  # what reached only the player's character in the opening
        self._first: dict[str, asyncio.Task] = {}  # the facts of a story that has no reply yet
        self.memory = Memory(store, roles)
        self.resting = False  # the player unloaded the models: nothing starts by itself until they go on
        self.ahead = None  # set by the narrator's side: planning and checking, after new cards and before everything else
        self.on_done = None  # set by the narrator's side: what to do when everything else is done
        self.on_finished = None  # set by the image queue: (story_id, card id)

    def start(self, story: dict) -> None:
        """Unfinished cards first, then the summaries of what the model can no longer see."""
        story_id = story["id"]
        if self.resting:
            return
        waiting = [k for k, p in (story["state"].get("characters") or {}).items() if p.get("card") == "pending"]
        growing = [k for k, p in (story["state"].get("characters") or {}).items() if due(p)] if self.roles.values(story_id)["world.cards_grow"] else []
        old = [k for k, p in sorted((story["state"].get("characters") or {}).items(), key=lambda c: not c[1].get("here")) if splits_itself(p)][:SPLIT_AT_ONCE]
        quiet = self._voiceless(story)
        if (waiting or growing or old or quiet or (self.ahead and self.ahead.wants_ways(story_id)) or self._unexplained(story) or self._unreminded(story) or self.memory.wanted(story) or self.memory.unread(story) or self._collects(story_id) or (self.ahead and self.ahead.wanted(story))) and story_id not in self._tasks:
            task = asyncio.create_task(self._run(story_id, waiting, growing, old))
            self._tasks[story_id] = task
            task.add_done_callback(lambda t: self._tasks.pop(story_id, None) if self._tasks.get(story_id) is t else None)

    def _voiceless(self, story: dict) -> list[str]:
        if not self.roles.values(story["id"])["world.speech"]:
            return []
        return [k for k, p in (story["state"].get("characters") or {}).items() if voiceless(p) and (story["id"], k) not in self._voices][:VOICES_AT_ONCE]

    def _unexplained(self, story: dict) -> list[str]:
        """What to work out by itself. A story that began without any facts gets them only when the player asks for it."""
        world = world_of(story)
        begun = any(t["kind"] == "narrator" for t in story["turns"])
        return [k for k in matter.unexplained(world) if not self._matters.get((story["id"], k), {}).get("over") and (k != "situation" or world.left_behind or not begun)]

    def _unreminded(self, story: dict) -> list:
        if not self.roles.values(story["id"])["world.matter_beside"]:
            return []
        return [m for m in matter.unreminded(world_of(story)) if (story["id"], matter.mark(m)) not in self._reminders]

    async def _remind(self, story_id: str) -> None:
        """Which facts are most easily told wrong? Asked once for each text."""
        for m in self._unreminded(self.store.get_story(story_id)):
            key = matter.mark(m)
            try:
                found = matter.easily_mixed(await self.roles.ask(story_id, matter.MIXER, f"The facts:\n{m.matter}", matter.Mixed, 250), m.matter)
            except StructuredError:
                found = []
            self._reminders[story_id, key] = found
            self.store.map_states(story_id, lambda state, key=key, found=found: {**state, "reminders": {**state.get("reminders", {}), key: found}})

    def _collects(self, story_id: str) -> bool:
        job = self.memory.collecting.get(story_id)
        return bool(job) and not job.get("over") and not job["error"]

    def choosing(self) -> bool:
        """Are three ways to go on being prepared? A picture waits for these."""
        return bool(self.ahead) and any(not t.done() and self.ahead.wants_ways(s) for s, t in self._tasks.items())

    @property
    def busy(self) -> bool:
        return any(not t.done() for t in [*self._tasks.values(), *self._first.values()])

    async def pause(self, story_id: str | None = None) -> None:
        """The story comes first. Unfinished cards stay marked and are picked up after the reply."""
        for key in [story_id] if story_id else list(self._tasks):
            if task := self._tasks.pop(key, None):
                task.cancel()
                await asyncio.wait({task})
        if not story_id:  # the memory of the graphics card is needed for something else
            for task in list(self._first.values()):
                task.cancel()
                await asyncio.wait({task})

    def ask_again(self, story_id: str, key: str) -> None:
        self._ideas.pop((story_id, key), None)

    def finish(self, story_id: str, world: World) -> None:
        for (story, key), idea in self._split.items():
            if story == story_id and (card := world.player if key == "player" else world.characters.get(key)):
                clothes.split(card, idea)
        for (story, key), idea in self._ideas.items():
            if story == story_id:
                fill(world, key, idea)
        for (story, key), text in self._voices.items():
            if story == story_id:
                give_voice(world, key, text)
        for (story, key), found in self._matters.items():
            if story == story_id and found["over"] and found["text"][0]:
                settle(world, key, found["id"], found["text"])
        world.reminders |= {key: found for (story, key), found in self._reminders.items() if story == story_id}
        for (story, key), idea in self._developed.items():
            if story == story_id:
                develop(world, key, idea)
        for (story, key, part), (text, id_) in self._rewritten.items():
            if story == story_id:
                rewrite(world, key, part, text, id_)

    async def rewrite(self, story_id: str, key: str, part: str) -> None:
        """The player waits for this, so it isn't one of the background tasks that a new action stops."""
        story = self.store.get_story(story_id)
        world = world_of(story)
        card = card_of(world, key)
        player = story["player"]
        name = player["name"] if key == "player" else card.name
        if part not in type(card).model_fields:
            raise Invalid("The player's own card has no such part.")
        shown = ("race", "sex", "age", "role", "about", "aliases", "faction", "conditions") if key != "player" else ("age", "pronouns", "faction")
        facts = {f: getattr(card, f) for f in (*shown, *PARTS) if getattr(card, f, None) and f != part}
        if key == "player" and player["description"]:
            facts["description"] = player["description"]
        plan = world.plan if part in ("goals", "secrets") and self.roles.values(story_id)["world.plan"] == "full" else None
        behind = [f"What is really going on: {plan.truth}" if plan.truth else "", *(f"{f.name} wants {f.wants}" for f in plan.forces if f.wants), *plan.ties] if plan else []
        others = [f"{p.name}{f', {p.role}' if p.role else ''}" for k, p in world.characters.items() if k != key][-15:]
        answer = await self.roles.ask(
            story_id, PART_WRITER,
            f"World: {setting(story)}\nTone: {story['tone']}\nThe player's character: {player['name']}\n\n"
            f"The newest story text:\n{chr(10).join(t['text'] for t in story['turns'][-6:])[-6000:] or story['opening'][-3000:]}\n\n"
            + (f"Behind the story, unknown to the player:\n{chr(10).join(x for x in behind if x)}\n\n" if any(behind) else "")
            + (f"Others on record: {'; '.join(others)}\n\n" if others else "")
            + f"The card of {name}:\n" + "\n".join(f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in facts.items())
            + (f"\nWhat passed between them and the player: {' / '.join(card.meetings)}" if key != "player" and card.meetings else "")
            + f"\n\nThe old text of \"{part}\", to be replaced: {getattr(card, part) or 'nothing yet'}\n"
            + f"Write the part \"{part}\" of {name}. {MIXED_LOOKS if part == 'looks' and clothes.mixed(card) else PARTS[part]}", Part, 300,
        )
        if plain(answer.text) == plain(getattr(card, part)):
            raise LLMError("The helper model wrote the same text again. The card is unchanged; try once more.")
        id_ = uuid.uuid4().hex
        # A reply that began meanwhile saves its own copy of the world at the end; `finish` puts the new text there too.
        self._rewritten[story_id, key, part] = answer.text, id_
        self._change(story_id, lambda w: rewrite(w, key, part, answer.text, id_))

    def put_back(self, story_id: str, key: str, part: str) -> None:
        self._rewritten.pop((story_id, key, part), None)
        self._change(story_id, lambda w: put_back(w, key, part))

    def _change(self, story_id: str, act) -> None:
        def change(state: dict) -> dict | None:
            world = World(**state)
            return world.model_dump() if act(world) else None

        self.store.map_states(story_id, change)

    def share(self, story_id: str) -> None:
        """What the story found becomes part of its world, if the player wants that. Never costs a turn."""
        try:
            if self.roles.values(story_id)["world.grow"] == "auto":
                self.store.found_in_play(story_id)
        except Exception:
            log.exception("Adding to the world failed")

    async def split(self, story_id: str, key: str) -> None:
        """Takes the clothes out of the looks of an old card. A text that can't be split without losing words stays as it is."""
        story = self.store.get_story(story_id)
        card = card_of(world_of(story), key)
        old = card.looks
        if not old:
            return
        idea = {"old": old, "looks": old, "clothes": "", "failed": False}
        try:
            answer = await self.roles.ask(story_id, clothes.SPLITTER, f"The text:\n{old}", clothes.shape_for(old), 200 + 2 * tokens(old))
            idea |= {"looks": answer.body, "clothes": answer.clothes}
        except StructuredError:
            idea["failed"] = True
        self._split[story_id, key] = idea

        def change(state: dict) -> dict | None:
            if story.get("atlas"):
                story["atlas"].follow(state)
            world = World(**state)
            card = world.player if key == "player" else world.characters.get(key)
            return world.model_dump() if card and clothes.split(card, idea) else None

        self.store.map_states(story_id, change)
        if idea["failed"]:
            log.info("The looks of a card couldn't be split without losing words")

    async def _run(self, story_id: str, waiting: list[str], growing: list[str], old: list[str] = ()) -> None:
        if self.ahead:
            await self.ahead.ways(story_id)  # first, so that they are there once the reply is read
        for key in waiting:
            try:
                story = self.store.get_story(story_id)
                world = world_of(story)
                person = world.characters.get(key)
                if not person or person.card != "pending":
                    continue
                idea = await self._write(story, person)
            except NotFound:
                return
            except LLMError as exc:
                log.warning("Writing a card failed: %s", exc)
                idea = None
            except Exception:
                log.exception("Writing a card failed")
                idea = None
            self._ideas[story_id, key] = idea

            def change(state: dict) -> dict | None:
                world = World(**state)
                return world.model_dump() if fill(world, key, idea) else None

            self.store.map_states(story_id, change)
            self.share(story_id)
            if idea and self.on_finished:
                self.on_finished(story_id, key)
        try:
            story = self.store.get_story(story_id)
            if any(t["kind"] == "narrator" for t in story["turns"]):
                await self._work_out(story_id, self._unexplained(story))
                await self._remind(story_id)
            elif self._unexplained(story) or self._unreminded(story):
                await asyncio.shield(self._first_facts(story_id))
        except NotFound:
            return
        except LLMError as exc:
            log.warning("Working out the facts failed: %s", exc)
        except Exception:
            log.exception("Working out the facts failed")
        if self.ahead:
            try:
                await self.ahead.catch_up(story_id)
                story = self.store.get_story(story_id)
                if any(t["kind"] == "narrator" for t in story["turns"]):  # what that found to be new
                    await self._work_out(story_id, self._unexplained(story))
                    await self._remind(story_id)
            except NotFound:
                return
            except LLMError as exc:
                log.warning("Working out the facts failed: %s", exc)
        try:
            await self._give_voices(story_id)
        except NotFound:
            return
        except LLMError as exc:
            log.warning("Finding out how people speak failed: %s", exc)
        except Exception:
            log.exception("Finding out how people speak failed")
        for key in old:
            try:
                await self.split(story_id, key)
            except NotFound:
                continue
            except LLMError as exc:
                log.warning("Splitting the looks of a card failed: %s", exc)
                break
            except Exception:
                log.exception("Splitting the looks of a card failed")
                break
        for key in growing:
            try:
                await self._develop(story_id, key)
            except NotFound:
                return
            except LLMError as exc:
                log.warning("Bringing a card up to date failed: %s", exc)
            except Exception:
                log.exception("Bringing a card up to date failed")
        await self.memory.catch_up(story_id)
        try:
            await self.memory.read(story_id)
            await self.memory.collect(story_id)
        except NotFound:
            return
        except Exception:
            log.exception("Collecting facts failed")
            if job := self.memory.collecting.get(story_id):
                job["error"] = "Something went wrong while going through the story."
        if self.on_done:
            await self.on_done(story_id)

    async def _work_out(self, story_id: str, keys: list[str], anew: bool = False) -> bool:
        """Writes the facts, has them read by somebody who knows nothing, and puts them right. What was reached before the player went on is kept."""
        done = False
        for key in keys:
            story = self.store.get_story(story_id)
            world = world_of(story)
            if key not in ("situation", "brought_up") and key not in world.quests or key == "brought_up" and not world.brought_up:
                continue
            old = s.id if (s := matter.current(world)) else ""
            quest, begun = world.quests.get(key), any(t["kind"] == "narrator" for t in story["turns"])
            if anew:
                self._matters.pop((story_id, key), None)
            at = self._matters.setdefault((story_id, key), matter.fresh())
            about, prompt, shape = fact_sources(story, world, quest, key), matter.QUEST_WRITER if quest else matter.SITUATION_WRITER, matter.QuestFacts if quest else matter.SituationFacts
            task = f'Settle the facts of the quest "{quest.name}".' if quest else f"Settle the facts behind this, which the story has just brought up: {world.brought_up[0]}" if key == "brought_up" else "Settle the facts of the situation the story is in now."
            await matter.work_out(self.roles, story_id, matter.writer(prompt, self.roles.values(story_id)), shape, about, task, at, lambda text: unshared.let_slip(world, "\n".join(t["text"] for t in story["turns"]), text))
            if not at["text"][0]:
                if key == "brought_up":  # not asked for again after every reply
                    now = world_of(self.store.get_story(story_id))
                    now.brought_up = now.brought_up[1:]
                    self.store.save_state(story_id, now.model_dump())
                    self._matters.pop((story_id, key), None)
                continue
            done = True

            def change(state: dict) -> dict | None:
                world = World(**state)
                return world.model_dump() if settle(world, key, at["id"], at["text"], anew, old) else None

            if begun and key in ("situation", "brought_up") and not anew:  # what the player turned to later was not there before
                now = world_of(self.store.get_story(story_id))
                if settle(now, key, at["id"], at["text"]):
                    self.store.save_state(story_id, now.model_dump())
                self._matters.pop((story_id, key), None)
            else:
                self.store.map_states(story_id, change)
        return done

    def forget_facts(self, story_id: str) -> None:
        self._matters.pop((story_id, "situation"), None)
        self._private.pop(story_id, None)

    def unready(self, story: dict) -> bool:
        """Does the first reply have to wait for the facts? One without them spoils everything after it."""
        return not self.resting and not any(t["kind"] == "narrator" for t in story["turns"]) and bool(self._unexplained(story) or self._unreminded(story))

    async def make_ready(self, story_id: str, world: World) -> None:
        """Before the first reply. What was begun while the player read goes on; stopping the reply doesn't stop it."""
        try:
            await asyncio.wait_for(asyncio.shield(self._first_facts(story_id)), LONGEST_WAIT)
        except (LLMError, NotFound, TimeoutError) as exc:
            log.warning("Working out the story failed: %s", exc)
        self._keep_private(story_id, world)
        self.finish(story_id, world)

    def _keep_private(self, story_id: str, world: World) -> None:
        if found := self._private.get(story_id):
            story = self.store.get_story(story_id)
            unshared.keep(world, found, story.get("opening") or "", story["player"]["name"])

    async def _find_private(self, story_id: str) -> None:
        """First of all, because the facts and the first reply go by it."""
        story, values = self.store.get_story(story_id), self.roles.values(story_id)
        if story_id in self._private or not values["memory.facts"] or not values["memory.knowers"] or any(t["kind"] == "narrator" for t in story["turns"]):
            return
        self._private[story_id] = await unshared.ask(self.roles, story_id, world_of(story), story["player"]["name"], (story.get("opening") or "")[-2500:])

        def change(state: dict) -> dict | None:
            world = World(**state)
            before = len(world.facts)
            self._keep_private(story_id, world)
            return world.model_dump() if len(world.facts) > before else None
        self.store.map_states(story_id, change)

    async def _begin(self, story_id: str) -> None:
        await self._find_private(story_id)
        await self._work_out(story_id, self._unexplained(self.store.get_story(story_id)))
        await self._remind(story_id)

    def _first_facts(self, story_id: str) -> asyncio.Task:
        if not (task := self._first.get(story_id)):
            task = self._first[story_id] = asyncio.create_task(self._begin(story_id))

            def over(t: asyncio.Task) -> None:
                self._first.pop(story_id, None)
                if not t.cancelled():
                    t.exception()  # whoever waits for it has been told
            task.add_done_callback(over)
        return task

    async def work_out(self, story_id: str, key: str) -> None:
        """Asked for with a button, also in a story that has long begun."""
        if not await self._work_out(story_id, [key], True):
            raise LLMError("The helper model gave no usable text. What was there is unchanged; try once more.")
        self._matters.pop((story_id, key), None)

    def write_facts(self, story_id: str, key: str, text: str, truth: str) -> None:
        """The player's own words. They count in every saved state, so that going back doesn't lose them."""
        self._matters.pop((story_id, key), None)
        now = world_of(self.store.get_story(story_id))
        if key != "situation" and key not in now.quests:
            raise NotFound("That quest no longer exists.")
        last = s.id if (s := matter.current(now)) else ""
        new = uuid.uuid4().hex[:8]

        def change(world: World) -> bool:
            if key != "situation":
                found = world.quests.get(key)
            elif not last and not matter.current(world):
                world.situations.append(found := Situation(id=new))
            else:
                found = next((s for s in world.situations if s.id == last), None)
            if not found:
                return False
            found.matter, found.truth = text.strip(), truth.strip()
            return True

        self._change(story_id, change)

    async def _give_voices(self, story_id: str) -> None:
        story = self.store.get_story(story_id)
        if not (keys := self._voiceless(story)):
            return
        world = world_of(story)
        others = [f"- {p.name}: {p.speech}" for k, p in world.characters.items() if p.here and p.speech and k not in keys]
        about = "\n".join("- " + ". ".join(x.rstrip(".") for x in (p.name, p.role, p.race, p.sex, f"{p.age} years old" if p.age else "", p.about[:300], p.personality[:300]) if x) for p in (world.characters[k] for k in keys))
        try:
            answer = await self.roles.ask(
                story_id, VOICES,
                f"World: {setting(story)}\nTone: {story['tone']}\n\nThe newest story text:\n{chr(10).join(t['text'] for t in story['turns'][-6:])[-5000:]}\n\n"
                + (f"How others here speak already:\n{chr(10).join(others)}\n\n" if others else "") + f"Decide it for these, each once:\n{about}", Voices, 120 + 130 * len(keys))
        except StructuredError:
            self._voices |= {(story_id, k): "" for k in keys}  # not again after every reply
            raise
        said = {plain(v.name): whole_sentences(" ".join(v.speech.split()), 320) for v in answer.people}
        found = {k: said.get(plain(world.characters[k].name), "") for k in keys}
        self._voices |= {(story_id, k): text for k, text in found.items()}

        def change(state: dict) -> dict | None:
            world = World(**state)
            return world.model_dump() if any([give_voice(world, k, text) for k, text in found.items()]) else None

        self.store.map_states(story_id, change)

    async def _develop(self, story_id: str, key: str) -> None:
        story = self.store.get_story(story_id)
        person = world_of(story).characters.get(key)
        if not person or not due(person.model_dump()):
            return
        room = "one or two" if person.dealings < 12 else "up to four"  # the more they matter, the more there is to say
        answer = await self.roles.ask(
            story_id, DEVELOPER,
            f"World: {setting(story)}\nTone: {story['tone']}\nThe player's character: {story['player']['name']}\n\n"
            f"The card of {person.name} now:\n" + "\n".join(f"{n}: {getattr(person, n) or 'empty'}" for n in ("race", "sex", "age", *Developed.model_fields))
            + (f"\nWears just now: {person.wears}" if person.wears else "") + f"\nFeelings about the player: {person.relationship:+d} of 100. {' / '.join(person.relationship_reasons.splitlines()[-5:])}\n\n"
            + f"What passed between them:\n{chr(10).join(person.meetings)}\n\nThe newest story text:\n{chr(10).join(t['text'] for t in story['turns'][-6:])[-6000:]}\n\n"
            + f"Write {room} short sentences for each field, never more than 60 words.", Developed, 900,
        )
        idea = self._developed[story_id, key] = {**answer.model_dump(), "dealings": person.dealings, "looks_before": person.looks}

        def change(state: dict) -> dict | None:
            world = World(**state)
            return world.model_dump() if develop(world, key, idea) else None

        self.store.map_states(story_id, change)

    async def _write(self, story: dict, person: Person) -> dict:
        passages = [t["text"] for t in story["turns"][-6:]]
        known = {k: v for k, v in person.model_dump(include={"race", "sex", "age", "role", "about", "looks", "usual_clothes", "personality", "speech", "goals", "secrets", "aliases"}).items() if v}
        world = world_of(story)
        social = bonds.on(world) and person.social is None
        others = [f"{p.name}{f', {p.role}' if p.role else ''}{f'. {p.about[:120]}' if p.about else ''}" for p in world.characters.values() if p.name != person.name][-15:]
        idea = await self.roles.ask(
            story["id"], CARD_WRITER + (SOCIAL if social else ""),
            f"World: {setting(story)}\nTone: {story['tone']}\nThe player's character: {story['player']['name']}{f". {story['player']['description']}"[:400] if social and story['player']['description'] else ''}\n\n"
            f"The story so far:\n{chr(10).join(passages)[-6000:]}\n\n"
            + (f"Others on record: {'; '.join(others)}\n\n" if others else "")
            + f"Write the card of: {person.name}\nAlready on the card: {known or 'nothing'}\n"
            f"What passed between them and the player: {' / '.join(person.meetings) or 'nothing yet'}", SocialIdea if social else CardIdea, 900 if social else 700,
        )
        if not self.roles.values(story["id"])["world.speech"]:
            idea.speech = ""
        return {**idea.model_dump(), "known": bool(person.personality and person.goals and person.looks)}
