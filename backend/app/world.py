"""The tracked world: what it holds, and how changes proposed by a model are checked before they count."""
import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from . import bonds, clothes, looks, party
from .chance import RandomEvent
from .facts import A_REPLY, EVERYONE, TO_SETTLE, Fact, Lasting, is_empty, lasts, sentence
from .party import Order, Terms
from .plan import ScenePlan, StoryPlan
from .reversal import belongs, edits
from .speech import Speaker, quotes
from .who import descriptive, differ, guess, told_name

from .rules import INJURED, CwnSheet, D6Sheet, FiveSheet, Mode, NpcStats, PfSheet, SimpleSheet, Threat, WordSheet, ask_for_everything, bring_back, convert, convert_npc, health_told, health_word, in_words, with_wounds

Score = Annotated[int, Field(ge=-100, le=100)]


class Item(BaseModel):
    name: str
    count: Annotated[int, Field(ge=1, le=99999)] = 1
    description: str = ""
    equipped: bool = False
    ref: str = ""  # the piece of equipment in the rules it is; empty: found by name
    magic: str = ""  # the magic item in the rules it is


class Stats(BaseModel):
    """None means nobody has worked them out yet."""

    simple_d20: NpcStats | None = None
    dnd5e: NpcStats | None = None
    pf2e: NpcStats | None = None
    opend6: NpcStats | None = None
    cwn: NpcStats | None = None
    none: None = None  # a story without a game system has no numbers for anybody


class Linked(BaseModel):
    """Something that can also have a card in the world several stories share (atlas.py)."""

    world_card: str = ""  # id of that card
    seed: dict[str, int] = {}  # what was taken from it: field -> mark of the value. Changed since, it no longer follows


class Earlier(BaseModel):
    """A text that was written again, kept so that the player can have it back."""

    id: str
    text: str = ""
    own: bool = False  # the player's own words
    known: bool = False  # a secret the player's character had found out


def tied_to(tie: str) -> str:
    """The name in "rival of: Marta Kell"."""
    return tie.rpartition(": ")[2].strip()


class Person(Linked):
    """Empty text and None mean "not known yet", and are shown that way."""

    name: str
    aliases: list[str] = []
    role: str = ""
    about: str = ""  # what is openly known, from their card in the world
    age: Annotated[int, Field(ge=0)] | None = None
    card: Literal["", "pending", "failed"] = ""  # pending: the rest is being written in the background
    edited: bool = False  # changed or made by the player, so undo doesn't remove it
    own: list[str] = []  # fields the player wrote; the story never rewrites those
    earlier: dict[str, list[Earlier]] = {}  # what a field said before the player had it written again, oldest first
    race: str = ""  # like sex and age: stays the same for good
    sex: str = ""
    dealings: int = 0  # how often they had to do with the player
    developed: int = 0  # the number of dealings when their card was last brought up to date
    merged: list[str] = []  # ids of cards that turned out to be the same person
    meetings: list[str] = []  # with the player, oldest first
    looks: str = ""  # the body only; used for pictures
    usual_clothes: str = ""
    wears: str = ""  # what they have on now; empty: the usual clothes
    looks_gone: str = ""  # words of the looks that the story ended, such as a shaved beard, so that nothing brings them back
    clothes_apart: Literal["", "yes", "failed"] = ""  # are the clothes out of the looks? Cards from before had them in one text
    split_from: int = 0  # mark of the text in the world's card that was split
    personality: str = ""
    speech: str = ""  # how they talk, with a sample line or two
    goals: str = ""
    secrets: str = ""
    secrets_known: bool = False  # has the player's character found them out?
    faction: str = ""
    ties: list[str] = []  # openly known connections to others, as "rival of: Marta Kell"; hidden ones are secrets
    location: str = ""
    health: str = "unhurt"  # follows the hit points once there are any, and without a game system the wounds among the conditions
    rules_before: str = ""  # without a game system: the rules this person's numbers were last used under
    alive: bool = True
    here: bool = False
    relationship: Score = 0
    relationship_reasons: str = ""  # one per line, newest last
    threat: Threat = ""
    hue: Annotated[int, Field(ge=0, lt=360)] | None = None  # colour of their speech and card border; lightness follows the theme
    voice: Annotated[str, Field(max_length=300)] = ""  # chosen for reading aloud; empty, or one that is gone: the app picks one
    companion: bool = False  # in the player's party: travels along and helps in fights
    loyalty: Annotated[int, Field(ge=0, le=100)] | None = None  # to the party's leader; None: never joined
    loyalty_reasons: str = ""  # one per line, newest last
    order: Order = Field(default_factory=Order)
    party: Terms = Field(default_factory=Terms)
    social: bonds.Social | None = None  # None: nobody has worked it out yet
    bond: bonds.Tie | None = None  # only in stories that play with bonds
    stats: Stats = Field(default_factory=Stats)
    conditions: list[str] = []
    inventory: dict[str, Item] = {}
    money: Annotated[int, Field(ge=0)] | None = None


class PlayerDetails(BaseModel):
    """The player's side of a character card. Name and description belong to the story, the rest to the world."""

    earlier: dict[str, list[Earlier]] = {}
    age: str = ""
    pronouns: str = ""
    looks: str = ""  # these four as on every card
    usual_clothes: str = ""
    wears: str = ""
    clothes_apart: Literal["", "yes", "failed"] = ""
    personality: str = ""
    goals: str = ""
    secrets: str = ""
    faction: str = ""
    hue: Annotated[int, Field(ge=0, lt=360)] = 80
    voice: Annotated[str, Field(max_length=300)] = ""


class Place(Linked):
    name: str
    inside: str = ""  # name of the larger place around it
    description: str = ""
    looks: str = ""
    terrain: str = ""
    happening: str = ""  # these five are true now and change with the story
    weather: str = ""
    temperature: str = ""
    light: str = ""
    hazards: str = ""
    things: str = ""
    connections: list[str] = []
    picture: str = ""  # id of the image chosen for it; empty: the newest one, "none": no image
    past: list[str] = []  # what happened there, oldest first
    seen: int | None = None  # when the player was last there, in minutes since the start


class QuestChange(BaseModel):
    name: str
    status: Literal["available", "active", "completed", "failed", "declined"] = Field("active", description="available: someone asked or offered, and the player hasn't said yes yet")
    objective: str = Field("", description="What has to be done, in one sentence. Never empty for a new quest")
    giver: str = Field("", description="Who asks for it or gives it, if anyone")
    reward: str = Field("", description="What was promised for it, if anything")
    people: list[str] = Field([], description="Names of the people it involves")
    done: list[str] = Field([], description="Only for a quest on record: the steps of its objective that this passage finished, copied from the record. Usually empty")


class Quest(QuestChange, Linked):
    matter: str = ""  # what it is about in plain words, as those concerned know it; see matter.py
    truth: str = ""  # what the player still has to find out, and who keeps it back
    told: list[str] = []  # the sentences of both the player has heard


class Already(BaseModel):
    text: str
    at: int = 0  # how many replies the story had


class Situation(BaseModel):
    """The same for a story, or a part of it, that no quest explains."""

    id: str = ""
    kind: str = ""  # empty: what the story as a whole is in. "event", "own": something that came up beside it. "request": what somebody is about to ask
    name: str = ""
    giver: str = ""
    people: list[str] = []
    matter: str = ""
    truth: str = ""
    told: list[str] = []
    at: int = 0  # how many replies the story had


class Faction(Linked):
    name: str
    description: str = ""
    standing: Score = 0


FactType = Literal["law", "race", "culture", "religion", "language", "history", "magic", "technology", "economy", "creature", "item", "lore"]


class Found(Linked):
    """A lasting fact about the world that came up in the story."""

    type: FactType
    name: str
    fact: str = ""


class Sheets(BaseModel):
    simple_d20: SimpleSheet = SimpleSheet()
    dnd5e: FiveSheet = FiveSheet()
    pf2e: PfSheet = PfSheet()
    opend6: D6Sheet = D6Sheet()
    cwn: CwnSheet = CwnSheet()
    none: WordSheet = WordSheet()


DEVELOP_AFTER = 5  # dealings with the player until a card is brought up to date
MEETINGS = 12  # kept per card; the newest few reach the narrator
PAST = 20


class World(BaseModel):
    """Everything undo has to restore. Saved whole with each version of a turn."""

    model_config = ConfigDict(extra="allow")

    rules_mode: Mode = "simple_d20"
    stats_mode: Literal[""] | Mode = ""  # the rules the numbers of others were last used under
    sheet: Sheets = Field(default_factory=Sheets)
    player: PlayerDetails = Field(default_factory=PlayerDetails)
    dead: bool = False
    fight_round: int = 0  # 0 means no fight is going on
    foe: str = ""  # id of the one the player last fought with, while a fight goes on under simple rules
    fight: dict = {}  # with a character built by 5e or Pathfinder rules: {round, first, foes}
    milestones: Annotated[int, Field(ge=0)] = 0  # levels earned by finished quests and not taken yet
    library_id: str = ""  # the character in the library this one began as
    pending_roll: dict | None = None  # a roll the player made by hand, used by the next action
    location: str = ""
    day: Annotated[int, Field(ge=1)] = 1
    minutes: Annotated[int, Field(ge=0, lt=1440)] = 480
    money: Annotated[int, Field(ge=0)] = 0
    characters: dict[str, Person] = {}
    locations: dict[str, Place] = {}
    inventory: dict[str, Item] = {}
    quests: dict[str, Quest] = {}
    situations: list[Situation] = []  # the newest last
    coming: Situation | None = None  # what somebody will ask for as soon as the moment is right
    brought_up: list[str] = []  # what the narrator came up with, and nobody has explained yet
    reminders: dict[str, list[str]] = {}  # what is easily mixed up in a text of facts, by the mark of that text
    already: list[Already] = []  # small things that are done and can't be done a second time
    left_behind: bool = False  # the player has turned to something else, so the next situation is to be worked out
    factions: dict[str, Faction] = {}
    found: dict[str, Found] = {}
    happened: list[str] = []  # ids of the world's events that took place
    facts: dict[str, Fact] = {}  # what must still be right much later, see facts.py
    life: bonds.Life | None = None  # the everyday life of the player's character, in stories that play with bonds
    plan: StoryPlan | None = None  # these three are written by ahead.py while the player reads
    scene: ScenePlan | None = None
    random_event: RandomEvent | None = None  # rolled while the player reads, and waiting to be told, see chance.py
    fix: list[str] = []  # what the last reply got wrong, for the next one
    _replies: int = PrivateAttr(0)  # how many the story has, for what is dated by them
    _house: dict = PrivateAttr({})  # settings that change the rules themselves
    _atlas: Any = PrivateAttr(None)  # the shared world this story is played in, if any

    @model_validator(mode="after")
    def follow_rules_mode(self):
        """Switching rules carries everyone's wounds over to the numbers of the new rules."""
        if self.stats_mode and self.stats_mode != self.rules_mode:
            # Rounds and rolls of one rule set mean nothing in the other.
            self.fight, self.fight_round, self.pending_roll, self.foe = {}, 0, None, ""
            self._change_to_or_from_words(self.stats_mode)
            for person in self.characters.values() if "none" not in (self.stats_mode, self.rules_mode) else ():
                old, new = getattr(person.stats, self.stats_mode), getattr(person.stats, self.rules_mode)
                if old and new:
                    new.hp = 0 if old.hp == 0 else max(1, round(new.max_hp * min(1, old.hp / old.max_hp)))
                elif old:
                    setattr(person.stats, self.rules_mode, convert_npc(old, self.rules_mode, person.threat))
        self.stats_mode = self.rules_mode
        for person in self.characters.values():
            guess(person)
            person.dealings = max(person.dealings, len(person.meetings))
            stats = self.stats_of(person)
            if not person.alive:  # also when their numbers were only worked out after the death
                person.health = "down"
                if stats:
                    stats.hp = 0
            elif self.rules_mode == "none":
                person.health = health_told(person.conditions)
            elif stats:
                person.health = health_word(stats)
        self.give_colours()
        return self

    def _change_to_or_from_words(self, before: str) -> None:
        """Without a game system, wounds are told in words. The numbers stay where they are, and come back with the rules."""
        if self.rules_mode == "none":
            old, sheet = self.sheet.none, in_words(getattr(self.sheet, before), before, self._learned(before))
            for i, name in enumerate(("good_at", "bad_at")):
                if (own := getattr(old, name)) and own != (old.written + ["", ""])[i]:
                    setattr(sheet, name, own)
            self.sheet.none = sheet
            for person in self.characters.values():
                if person.alive:
                    stats = getattr(person.stats, before)
                    states = [c for e in (stats.effects if stats else []) if not e.get("hidden") for c in e.get("conditions") or []]
                    person.conditions = with_wounds(list(dict.fromkeys([*person.conditions, *states])), person.health)
                person.rules_before = before
        elif before == "none":
            if self.sheet.none.before == self.rules_mode:
                sheet = convert(self.sheet, self.rules_mode, "none")
                sheet.hp = 0 if self.dead else sheet.hp
                setattr(self.sheet, self.rules_mode, sheet)
            for person in self.characters.values():
                last = getattr(person.stats, person.rules_before, None) if person.rules_before else None
                if last and person.rules_before != self.rules_mode:
                    last = convert_npc(last, self.rules_mode, person.threat)
                elif not last and (last := getattr(person.stats, self.rules_mode)) is None and health_told(person.conditions) != "unhurt":
                    last = NpcStats.for_threat(self.rules_mode, person.threat)
                if last:
                    last, person.conditions = bring_back(last, person.conditions)
                    setattr(person.stats, self.rules_mode, last)

    def _learned(self, mode: str) -> list[str]:
        """The spells and special training on a sheet made by the rules, by name."""
        from .systems import ENGINES
        choices = getattr(getattr(self.sheet, mode), "choices", None)
        if mode not in ENGINES or not choices:
            return []
        pack, picked = ENGINES[mode].load(), [c for group in choices.values() for c in group]
        return [known[c]["name"] for kind in ("spells", "foci", "edges") if isinstance(known := getattr(pack, kind, None), dict) for c in dict.fromkeys(picked) if c in known]

    def give_colours(self) -> None:
        """Everyone gets a hue far from the others', and above all from those in the same scene."""
        for person in self.characters.values():
            if person.hue is None:
                apart = lambda hue, others: min((min(abs(hue - o), 360 - abs(hue - o)) for o in others), default=360)  # noqa: E731
                near = [self.player.hue, *(p.hue for p in self.characters.values() if p.hue is not None and p.here)]
                every = [p.hue for p in self.characters.values() if p.hue is not None]
                person.hue = max(range(20, 380, 30), key=lambda h: (min(apart(h % 360, near), 60), apart(h % 360, every))) % 360

    def house(self, name: str, usual: str) -> str:
        if name == "bonds.show" and self.rules_mode == "none":
            return usual  # no numbers there, whatever the setting says
        return self._house.get(name) or usual

    def stats_of(self, person: Person) -> NpcStats | None:
        return getattr(person.stats, self.rules_mode)

    def give_stats(self, person: Person, threat: str) -> NpcStats:
        """The standard numbers for how dangerous someone is, unless they already have their own."""
        if self.stats_of(person) is None and self._atlas:
            self._atlas.numbers(self, person)
        if self.rules_mode == "none":  # how dangerous someone is stays on the card; there are no numbers for it
            person.threat = person.threat or threat
            return NpcStats()
        if self.stats_of(person) is None:
            person.threat = person.threat or threat or "ordinary"
            setattr(person.stats, self.rules_mode, NpcStats.for_threat(self.rules_mode, person.threat))
        return self.stats_of(person)

    @property
    def now(self) -> int:
        return (self.day - 1) * 1440 + self.minutes

    def out_of_fight(self, key: str) -> None:
        """They are on the player's side now, so nobody fights them any more. Under 5e the table ends a fight without enemies."""
        if self.foe == key:
            self.foe, self.fight_round = "", 0
        if self.fight:
            self.fight["foes"] = [f for f in self.fight.get("foes", []) if f["id"] != key]

    def merge(self, keep: str, gone: str) -> None:
        """Two cards turned out to be one person. `keep` wins; the other one fills its gaps."""
        first = next(k for k in self.characters if k in (keep, gone))
        a, b = self.characters[keep], self.characters.pop(gone)
        # Race, sex and age don't change: what the player wrote counts, then the card that was there first.
        one, two = (a, b) if first == keep else (b, a)
        if two is a and differ(a, b) and b.looks and "looks" not in a.own:
            a.looks, a.looks_gone, a.clothes_apart, a.usual_clothes, a.wears = b.looks, b.looks_gone, b.clothes_apart, b.usual_clothes, b.wears  # the newer description is of somebody else
        elif not a.looks:
            a.clothes_apart = b.clothes_apart
        for field in ("race", "sex", "age"):
            by_hand = next((p for p in (a, b) if field in p.own), None)
            value = getattr(by_hand, field) if by_hand else getattr(one, field) or getattr(two, field)
            setattr(a, field, value)
        a.own = list(dict.fromkeys([*a.own, *(f for f in b.own if f in ("race", "sex", "age") or not getattr(a, f, None))]))
        a.dealings, a.developed = a.dealings + b.dealings, min(a.developed, b.developed)
        if not a.world_card:
            a.world_card, a.seed = b.world_card, b.seed
        elif b.world_card and b.world_card != a.world_card:
            a.merged.append(b.world_card)  # so that meeting them again finds this card
        for field in ("role", "about", "age", "looks", "usual_clothes", "wears", "personality", "speech", "goals", "secrets", "faction", "location", "threat"):
            setattr(a, field, getattr(a, field) or getattr(b, field))
        a.aliases = [n for n in dict.fromkeys([*a.aliases, b.name, *b.aliases]) if n != a.name]
        a.ties = [t for t in dict.fromkeys([*a.ties, *b.ties]) if tied_to(t) not in (a.name, b.name)]
        a.merged += [gone, *b.merged]
        a.meetings = (b.meetings + a.meetings)[-MEETINGS:]
        a.relationship_reasons = "\n".join(x for x in (b.relationship_reasons, a.relationship_reasons) if x)
        a.relationship = a.relationship or b.relationship
        a.inventory = {**b.inventory, **a.inventory}
        a.conditions = list(dict.fromkeys([*a.conditions, *b.conditions]))
        if b.companion and not a.companion:
            a.companion, a.loyalty, a.loyalty_reasons, a.order = True, b.loyalty, b.loyalty_reasons, b.order
        if a.party == party.Terms():
            a.party = b.party
        a.social, a.bond = a.social or b.social, a.bond or b.bond
        if self.life and self.life.event and self.life.event.person == gone:
            self.life.event.person = keep
        for person in self.characters.values():
            if person.order.target == gone:
                person.order.target = keep
        if a.order.target == keep:
            a.order = Order()
        self.foe = keep if self.foe == gone else self.foe
        if b.here and not a.here:
            a.location = b.location
        a.here, a.alive = a.here or b.here, a.alive and b.alive
        a.secrets_known = a.secrets_known or b.secrets_known
        a.money = b.money if a.money is None else a.money
        if self.stats_of(a) is None:
            a.stats = b.stats
        foes = {}  # by id, so that nobody stands in a fight twice
        for foe in self.fight.get("foes", []):
            foe = {**foe, "id": keep, "person": keep, "name": a.name} if foe.get("person") == gone else foe
            foes.setdefault(foe["id"], foe)
        if self.fight:
            self.fight["foes"] = list(foes.values())
        if a.companion:
            self.out_of_fight(keep)
        for quest in self.quests.values():
            quest.people = list(dict.fromkeys(a.name if n == b.name else n for n in quest.people))
            quest.giver = a.name if quest.giver == b.name else quest.giver
        self.renamed(b.name, a.name)

    def renamed(self, old: str, new: str) -> None:
        """Facts and ties name people and places. A fact's text stays as it was told."""
        for person in self.characters.values():
            person.ties = [f"{t.rpartition(': ')[0]}: {new}" if tied_to(t) == old else t for t in person.ties]
        for fact in self.facts.values():
            fact.who = list(dict.fromkeys(new if n == old else n for n in fact.who))
            fact.known_by = list(dict.fromkeys(new if n == old else n for n in fact.known_by))
            fact.where = new if fact.where == old else fact.where

    def merge_places(self, keep: str, gone: str) -> None:
        """The same for two places."""
        a, b = self.locations[keep], self.locations[gone]
        for field in ("inside", "description", "looks", "terrain", "hazards", "things", "weather", "temperature", "light", "happening"):
            setattr(a, field, getattr(a, field) or getattr(b, field))
        a.connections = list(dict.fromkeys([*a.connections, *b.connections]))
        a.past = [*b.past, *a.past][-PAST:]
        a.seen = max((s for s in (a.seen, b.seen) if s is not None), default=None)
        del self.locations[gone]
        self.renamed(b.name, a.name)
        now = lambda n: a.name if n == b.name else n  # noqa: E731
        self.location = now(self.location)
        for person in self.characters.values():
            person.location = now(person.location)
        for place in self.locations.values():
            place.connections = [n for n in dict.fromkeys(map(now, place.connections)) if n != place.name]
            place.inside = now(place.inside) if now(place.inside) != place.name else ""

    @property
    def place(self) -> Place | None:
        return next((p for p in self.locations.values() if p.name == self.location), None)

    def rename(self, before: "World") -> None:
        """People, quests and places refer to each other by name, so a new name has to reach them all."""
        for group in ("characters", "locations"):
            for key, old in getattr(before, group).items():
                new = getattr(self, group).get(key)
                if not new or new.name == old.name:
                    continue
                self.renamed(old.name, new.name)
                swap = lambda names: [new.name if n == old.name else n for n in names]  # noqa: E731
                if group == "characters":
                    for quest in self.quests.values():
                        quest.people, (quest.giver,) = swap(quest.people), swap([quest.giver])
                    continue
                self.location, = swap([self.location])
                for person in self.characters.values():
                    person.location, = swap([person.location])
                for place in self.locations.values():
                    place.connections = swap(place.connections)
                    place.inside, = swap([place.inside])

    @property
    def current_sheet(self):
        return getattr(self.sheet, self.rules_mode)

    def pass_time(self, minutes: int) -> None:
        total = self.minutes + minutes
        self.day += total // 1440
        self.minutes = total % 1440

    def clock(self) -> str:
        return f"Day {self.day}, {self.minutes // 60:02d}:{self.minutes % 60:02d}"


def keep_edited(before: dict, after: dict) -> dict:
    """Going back in the story removes the cards made since, except those the player worked on."""
    kept = {k: {**p, "here": False} for k, p in (before.get("characters") or {}).items()
            if p.get("edited") and k not in (after.get("characters") or {})}
    if facts := _facts_kept(before.get("facts") or {}, after.get("facts") or {}):
        after = {**after, "facts": facts}
    if not after.get("situations") and before.get("situations"):  # the player had them worked out later
        after = {**after, "situations": before["situations"][-1:]}
    if not kept:
        return after
    fighting = {after.get("foe"), *(f.get("person") for f in (after.get("fight") or {}).get("foes", []))}
    same = {i for p in kept.values() for i in p.get("merged", [])} - fighting  # the player said they are one person
    return {**after, "characters": {**{k: p for k, p in (after.get("characters") or {}).items() if k not in same}, **kept}}


def _facts_kept(before: dict, after: dict) -> dict | None:
    """Going back removes the facts found since, but nothing the player wrote, changed or pinned on those that stay."""
    out = dict(after)
    for key, fact in before.items():
        if key not in after:
            if fact.get("own"):
                out[key] = fact
        elif fact.get("edited"):
            out[key] = {**fact, **{k: after[key].get(k) for k in ("state", "ended", "replaced_by") if k in after[key]}}
        elif fact.get("pinned") != after[key].get("pinned"):
            out[key] = {**after[key], "pinned": fact.get("pinned", False)}
    return out if out != after else None


def sheet_under(state: dict, to: Mode):
    """The player's sheet as it would be under other rules, or without any."""
    world = World(**state)
    if to == world.rules_mode:
        return world.current_sheet
    if to == "none" or (world.rules_mode == "none" and world.sheet.none.before == to):
        return World(**{**world.model_dump(), "rules_mode": to}).current_sheet
    return convert(world.sheet, to, world.rules_mode)


def world_of(story: dict) -> World:
    """A story's state, knowing the shared world around it."""
    world = World(**story["state"])
    world._atlas = story.get("atlas")
    world._house = {**(story.get("house") or {}), "name": (story.get("player") or {}).get("name", "")}
    world._replies = sum(t["kind"] == "narrator" for t in story.get("turns") or [])
    return world


def new_id() -> str:
    return uuid.uuid4().hex[:8]


# --- what the model may propose ---


class Interaction(BaseModel):
    """Someone who dealt directly with the player's character this turn. This is what earns a card."""

    name: str = Field(description="Their name if the passage gives it, otherwise a short description such as old ferryman")
    how: Literal["talk", "fight", "trade", "help", "other"]
    quote: str = Field(description="At most ten words, copied exactly from the passage, that show it")
    what_happened: str = Field(description="What passed between them, at most 20 words")


class PersonChange(BaseModel):
    name: str
    same_as: str = Field("", description="Only if this person is already on record under another name: that recorded name. Otherwise empty")
    new_name: str = Field("", description="Only if the record has a description instead of a name, such as Unnamed guard, and the passage now gives their real name: that name")
    race: str = Field("", description="Their race or species in one or two words, such as human or drow, if the passage shows it")
    sex: str = Field("", description="female, male or another word, if the passage shows it")
    looks: str = Field("", description="How the passage describes their body: build, skin, hair, face, scars. Never clothes. At most 20 words")
    wears: str = Field("", description="Only when the passage shows them putting on, taking off, changing, losing or ruining clothes, or when they are new: everything they have on afterwards, at most 25 words. usual when they are back in their usual clothes. Otherwise empty")
    wears_quote: str = Field("", description="At most ten words, copied exactly from the passage, that show it")
    looks_now: str = Field("", description="Only when the passage shows a lasting change of their body, such as a shave, hair cut or dyed, a new scar or tattoo, a lost eye: their whole looks afterwards, from the looks on record, with only that changed. Otherwise empty")
    looks_quote: str = Field("", description="At most ten words, copied exactly from the passage, that show the change of their body")
    faction: str = ""
    threat: Threat = Field("", description="How dangerous this person would be in a fight")
    carries: list[str] = Field([], description="Weapons, armor and belongings the passage shows on this person")
    conditions: list[str] | None = Field(None, description="Lasting states in one to four words, such as poisoned or tied up; empty when they ended")
    alive: bool = True
    here: bool = Field(description="Is this person with the player at the end of the passage?")
    relationship_change: Annotated[int, Field(ge=-30, le=30)] = 0
    relationship_reason: str = Field("", description="Why their feelings changed, in a few words")
    secret_revealed: bool = Field(False, description="Did the player find out this person's secret in this passage?")


class PartyChange(BaseModel):
    name: str
    joined: bool = Field(False, description="Did they agree in this passage to travel with the player from now on?")
    left: bool = Field(False, description="Did they part ways with the player for good, or get sent away, in this passage?")
    reason: str = Field("", description="What the player did that changes their loyalty, at most 12 words")
    unforgivable: bool = Field(False, description="Is this the very thing their card says they would leave at once over, or as good as that?")
    loyalty_change: Annotated[int, Field(ge=-100, le=100)] = Field(0, description="Usually 0. -20 to -5 when the player acts against who they are, breaks a promise or treats them badly; 3 to 10 for loyalty shown, amends or an honest talk")
    new_order: str = Field("", description="Only when the player told this member to keep doing something from now on, such as wait here or guard the door: the order in a few words. none when the player took an order back. Otherwise empty")


class ItemChange(BaseModel):
    name: str
    count: Annotated[int, Field(ge=1, le=9999)] = 1
    description: str = ""
    quote: str = Field(description="Exact words from the passage that show this change of hands")


class Content(BaseModel):
    name: str = Field(description="Short name of the thing, such as Clay vial with amber residue")
    count: Annotated[int, Field(ge=1, le=9999)] = 1
    description: str = Field("", description="What it looks like and what is known about it, at most 25 words")


class Unpacked(BaseModel):
    container: str = Field(description="The recorded item that was opened, untied, unwrapped or taken apart")
    contents: list[Content] = Field(description="Each separate thing that was in it")
    container_stays: bool = Field(False, description="true for something worth keeping in itself, such as a backpack or a chest; false for a bundle, parcel or wrapping")


class FactionChange(BaseModel):
    name: str
    description: str = ""
    standing_change: Annotated[int, Field(ge=-30, le=30)] = 0


def _place_schema(schema: dict) -> None:
    ask_for_everything(schema)


class PlaceChange(BaseModel):
    model_config = ConfigDict(json_schema_extra=_place_schema)

    name: str
    description: str = Field("", description="What kind of place it always is, at most 15 words")
    looks: str = Field("", description="What it looks like, for a picture, at most 20 words")
    terrain: str = Field("", description="Ground and surroundings in a few words, such as steep muddy bank")
    happening: str = Field("", description="What is going on there at the end of the passage, at most 15 words")
    weather: str = Field("", description="At most 4 words")
    temperature: str = Field("", description="At most 4 words")
    light: str = Field("", description="At most 4 words")
    hazards: str = Field("", description="Dangers of the place itself, at most 6 words; none when the passage shows that the recorded ones are over")
    things: str = Field("", description="Notable objects there, at most 10 words")
    inside: str = Field("", description="The larger known place this one lies inside, such as the town around a cellar. Otherwise empty")
    connections: list[str] = Field([], description="Names of places the passage says can be reached from there, without remarks")


def _update_schema(schema: dict) -> None:
    ask_for_everything(schema)
    place = schema["properties"]["location"]
    schema["properties"]["location"] = next(o for o in place["anyOf"] if o.get("type") != "null")


class WorldUpdate(BaseModel):
    model_config = ConfigDict(json_schema_extra=_update_schema)

    location: PlaceChange | None = Field(None, description="Where the player is at the end of the passage")
    event: str = Field("", description="What happened in this passage, past tense, at most 20 words")
    minutes_passed: Annotated[int, Field(ge=0, le=20160)] = 5
    dealt_with_player: list[Interaction] = Field([], description="Everyone the player's character talked, fought or traded with, or who helped or was targeted")
    people: list[PersonChange] = Field([], description="Changes to those people and to anyone already on record")
    party: list[PartyChange] = Field([], description="Members of the player's party whose loyalty changed, and people who joined or left it")
    items_gained: list[ItemChange] = []
    items_lost: list[ItemChange] = []
    unpacked: list[Unpacked] = Field([], description="Only when the passage shows what is inside something the player carries")
    money_change: int = 0
    money_quote: str = ""
    quests: list[QuestChange] = []
    factions: list[FactionChange] = []
    conditions_gained: list[str] = []
    conditions_ended: list[str] = []
    player_wears: str = Field("", description="Only when the passage shows the player's character putting on, taking off, changing, losing or ruining clothes: everything they have on afterwards, at most 25 words. usual when they are back in their usual clothes. Otherwise empty")
    player_wears_quote: str = Field("", description="At most ten words, copied exactly from the passage, that show it")
    player_looks: str = Field("", description="Only when the passage shows a lasting change of the body of the player's character, such as a shave, hair cut or dyed, a new scar: their whole looks afterwards, from the looks on record, with only that changed. Otherwise empty")
    player_looks_quote: str = Field("", description="At most ten words, copied exactly from the passage, that show the change of their body")
    speakers: list[Speaker] = Field([], description="One entry for each numbered quote")


class Discovery(BaseModel):
    type: FactType
    name: str = Field(description="Short name for it, such as Ban on night fishing")
    fact: str = Field(description="What is true about it from now on, in one or two sentences that make sense alone")
    quote: str = Field(description="Exact words from the passage that say so")


class LivingUpdate(WorldUpdate):
    """For a story in a world of its own, which remembers what is found."""

    discoveries: list[Discovery] = Field([], description="Usually empty. Lasting facts about the world that this passage states for the first time")
    events_happened: list[str] = Field([], description="Names of the events listed under what may happen that took place in this passage")


def _no_free_change(schema: dict) -> None:
    for name in ("relationship_change", "relationship_reason"):
        schema["properties"].pop(name, None)


class PersonSeen(PersonChange):
    """With bonds, the moments say what happened and code decides what it changes."""

    model_config = ConfigDict(json_schema_extra=_no_free_change)


class BondUpdate(bonds.Reported, WorldUpdate):
    people: list[PersonSeen] = Field([], description="Changes to those people and to anyone already on record")


class LivingBondUpdate(bonds.Reported, LivingUpdate):
    people: list[PersonSeen] = Field([], description="Changes to those people and to anyone already on record")


LIVING = """
- discoveries: at most two, and only what would still be true for someone else who comes here years later: a law, a custom, a kind of creature, a famous item, a belief, a piece of history. Never people, places, groups, plans, opinions or what just happened. Nothing that is already known."""


UPDATER = """You keep the records of a role-playing game. Read the newest passage and report only what it changed. Leave out everything that stayed the same.

- dealt_with_player: first decide who dealt directly with the player's character in this passage: anyone who spoke with them, fought, traded, helped, or was the target of their action. Leave out bystanders, crowds and people only seen or mentioned. An empty list is fine.
- people: one entry for each of those, and for anyone on record who appears or changes. Nobody else, and never the player's character.
- party: only when someone joins or leaves the player's party, when what the player did in this passage changes how loyal a member is, or when the player gives a member an order that lasts. If the player did what a card says that member would leave at once over, unforgivable is true. Fighting side by side alone changes nothing. Offering to join isn't joining.
- Use names already on record when it is the same person, place, item or quest. If a recorded person now goes by another name, give the recorded one in same_as.
- When someone recorded by a description, such as Unnamed guard or old ferryman, tells their name or is called by it, put the name in new_name. Do this for each of them, in the very passage where the name comes up, or later if the record still lacks it.
- Items and money: only what physically came into or left the player's possession in this passage. Seeing, wanting or being offered something doesn't count. Copy the exact words that show it into the quote.
- unpacked: when the passage shows the separate things inside a bundle, parcel, pouch or chest the player carries, list every one of them with a description. Don't repeat them under items_gained or the bundle under items_lost.
- Coins are money, not items; report an amount only when the passage states it.
- Quests: a goal the player took on or finished. Not every small action. When someone asks the player for help with something that takes effort, or offers a task, and the player hasn't agreed yet, report it with the status available, what has to be done, who gives it and the promised reward. Keep the recorded name when it is about something already asked. It becomes active only when the player agrees, and declined when the player refuses.
- done: of a quest on record, only those steps of its objective that this passage shows finished, copied from the record. Talking about a step, planning it or setting out for it finishes nothing. The objective of a quest on record never changes.
- Location: a short name for the place where the player is at the end: the very spot, such as an alley, an inn or a room, not the whole city or region around it, which goes into inside. Keep the recorded name if the player is still there.
- For the place, fill in weather, temperature, light, hazards and terrain only when the passage states or clearly shows them; otherwise leave them empty.
- Wounds and hit points are counted elsewhere; don't report them.
- Someone who dies in this passage gets an entry with alive false.
- Conditions: lasting states of the player such as poisoned or frightened.
- wears and player_wears: only for whom clothes changed in this passage. Start from the clothes on record, so that taking off a cloak keeps the rest. Being seen, admired or described in the same clothes is no change. Weapons and things in the hands aren't clothes.
- looks_now and player_looks: only for whose body changed for good in this passage. Copy the looks on record and change only what changed: after a shave the beard is gone, and the scars and the eyes stay. Being seen, admired or described is no change, nor are wet hair, blushing, dirt, a pose, a mood or a disguise. A fresh wound is a condition; the scar it leaves belongs to the looks.
- speakers: for each numbered quote, who says it. Use the recorded name or the one the passage gives; the player's character by name too. Leave who empty for titles, thoughts, signs and whenever the passage doesn't make it clear.
- Write in English."""
# Without a game system nobody counts wounds, so the records have to.
WOUNDS_COUNTED = "- Wounds and hit points are counted elsewhere; don't report them."
WOUNDS_TOLD = ("- Wounds: nobody else keeps count of them. Each one is a condition in a few words that say how bad it is, such as deep cut on the arm: the player's under conditions_gained, those of others in their conditions. "
               "Once it has healed or no longer matters, it goes under conditions_ended, or out of that person's conditions.")
DEATH = re.compile(r"\b(die[sd]?|dying|dead|death|kill(s|ed)?|lifeless|last breath|slain|perish(es|ed)?|no more)\b", re.I)


class Fate(BaseModel):
    """Only where the player's character can die, and no dice say so."""

    player_died: bool = Field(False, description="true only if the passage plainly tells that the player's character is dead now")


def plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _bare(name: str) -> str:
    return re.sub(r"^(the|a|an) ", "", plain(name))


def _find(group: dict, name: str) -> str | None:
    """Match "Tomas" to "Tomas the miller" or to an alias, but not to a different full name."""
    wanted = _bare(name)
    if not wanted:
        return None
    names = [(key, _bare(n)) for key, item in group.items() for n in (item.name, *getattr(item, "aliases", ()))]
    for key, known in names:
        if known == wanted:
            return key
    close = {k for k, known in names if known.startswith(wanted + " ") or wanted.startswith(known + " ")}
    if not close:  # "the innkeeper", when there is one innkeeper
        close = {k for k, item in group.items() if (role := _bare(getattr(item, "role", ""))) and role == wanted}
    return close.pop() if len(close) == 1 else None


# "Find the missing guests" and "Find the silver watch" are not the same request.
ANY_QUEST = {w[:5] for w in "find help bring take search look deliver return retrieve recover investigate back with from into about quest task missing lost".split()}


def find_quest(world: World, quest: QuestChange) -> str | None:
    """Models rename quests: "Investigate the stolen grain" is "The stolen grain" from the same person."""
    if key := _find(world.quests, quest.name):
        return key
    words = lambda name: {w[:5] for w in _bare(name).split() if len(w) > 3} - ANY_QUEST  # noqa: E731
    giver = world.characters[k].name if (k := find_person(world, quest.giver)) else ""
    mine, close = words(quest.name), []
    for key, known in world.quests.items():
        theirs = words(known.name)
        if known.status not in ("available", "active") or not mine & theirs or giver and known.giver and giver != known.giver:
            continue
        answered = giver and giver == known.giver and known.status == "available" and quest.status != "available"
        if mine <= theirs or theirs <= mine or answered:
            close.append(key)
    return close[0] if len(close) == 1 else None


def find_person(world: World, name: str) -> str | None:
    """Someone present is preferred, so "bandit" means the one standing here."""
    here = {k: p for k, p in world.characters.items() if p.here and p.alive}
    return _find(here, name) or _find(world.characters, name)


def meet(world: World, name: str) -> str | None:
    """Someone on record, or else someone of the world the story is now reaching."""
    if key := find_person(world, name):
        return key
    if world._atlas and (id_ := world._atlas.find("character", name, world._atlas.here(world))):
        return world._atlas.bring(world, id_)
    return None


def _known(value: str) -> str:
    value = value.strip()
    return "" if re.match(r"(unknown|none|n/a|not (applicable|set|recorded|stated|mentioned|specified|described)|unspecified|same|unchanged)\b", value, re.I) else value


CLOCK = re.compile(r"\b(?:(this|that|last|every|each|next|yesterday|tomorrow|good|one|the other|by|all|until|till|since|before) +)?(midnight|nightfall|night|dusk|sunset|twilight|evening|afternoon|noon|midday|dawn|daybreak|sunrise|morning)\b", re.I)
HOURS = {"midnight": 0, "nightfall": 21, "night": 22, "dusk": 19, "sunset": 19, "twilight": 19, "evening": 19, "afternoon": 15, "noon": 12, "midday": 12, "dawn": 6, "daybreak": 6, "sunrise": 6, "morning": 8}


def time_told(opening: str) -> int | None:
    """Minutes after midnight, when an opening says what time of day it is. "This morning" and "every night" tell of another time."""
    found = next((m for m in CLOCK.finditer(opening) if not m[1]), None)
    return HOURS[found[2].lower()] * 60 if found else None


def _short(value: str, limit: int = 220) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[:limit].rsplit(" ", 1)[0] + "…"


def _backed(value: str, text: str) -> bool:
    """Does the passage mention at least one word of this? Compared by word beginnings, so "rain" fits "rainy"."""
    words = text.split()
    return any(w.startswith(part[:4]) for part in plain(value).split() if len(part) > 2 for w in words)


def change(text: str, *, character: str = "", location: str = "", event: bool = False, part: str = "") -> dict:
    """One line of a turn's history. The ids tie it to the cards it belongs on, and `part` says what changed on the card:
    wears, looks or conditions."""
    ids = {"character": character, "location": location, "event": event, "part": part}
    return {"text": text, **{k: v for k, v in ids.items() if v}}


def noting(world: World, changes: list[dict]):
    """A function that adds a line to `changes`, with what the world changed since the line before."""
    before = world.model_dump()

    def note(line: str, **ids) -> None:
        nonlocal before
        after = world.model_dump()
        made = [e for e in edits(before, after) if belongs(e[0], ids.get("character", ""), ids.get("location", ""), ids.get("part", ""))]
        changes.append({**change(line, **ids), **({"edits": made} if made and not ids.get("event") else {})})
        before = after

    return note


def take_to_heart(world: World, minds: dict) -> list[dict]:
    """What follows when party members hold the player's deed or order against them. Returns what changed."""
    changes: list[dict] = []
    for person in party.members(world, here=True).values():
        person.order.weighed = True
    note = noting(world, changes)
    for key, mind in minds.items():
        person = world.characters.get(key)
        if not person or not person.companion:
            continue
        if mind["told"]:
            if person.order.kind == "other":
                person.order = Order()
            note(f"{person.name} refuses" + (f": {mind['why']}" if mind["why"] else ""), character=key, event=True)
        _move_loyalty(world, key, party.AGAINST, mind["deed"] == "unforgivable", mind["why"], note)
    return changes


def apply_update(
    world: World, update: WorldUpdate, passage: str, player_name: str, hurt: bool, struck: tuple[str, ...] = (), new_cards: bool = True,
    limits: tuple[int, int] = (50, 4), told: str = "", asked: bool = False, minds: dict | None = None, roll: dict | None = None,
    known: list[str] | None = None, entry: int = 0, unlucky: str = "", went: str = "", began: str = "",
) -> tuple[list[dict], list[str]]:
    """Change `world` in place. Returns (what changed, what was refused).

    `struck` holds the ids of those the dice left standing this turn, so the text can't kill them.
    `told` is what the player wrote as story: deaths and injuries in it need no dice.
    `asked`: someone was free to offer a quest in this passage, which the player can't have answered yet.
    `limits`: the relationship at which people join the party, and how many fit in it.
    `minds`: party members who already took the player's deed badly this turn, so it doesn't count twice.
    `roll`: how this turn's dice fell, which says how well something was said. Only bonds ask for it.
    `known`: ids of the lasting facts the helper was shown, in that order. `entry`: the turn this passage is.
    `went`: what whereabouts.py found out about the place.
    """
    changes: list[dict] = []
    refused: list[str] = []
    text = plain(passage)
    note = noting(world, changes)

    def quoted(quote: str) -> bool:
        # Models shorten long quotes with dots; one real piece is enough.
        return any(len(words := plain(part)) >= 6 and words in text for part in re.split(r"\.\.\.|…", quote))

    today = world.day
    if update.minutes_passed:
        world.pass_time(update.minutes_passed)
    if bonded := bonds.on(world):
        world.life = world.life or (bonds.Life() if bonds.everyday(world) else None)
        bonds.pass_days(world, today)
    _apply_place(world, update, text, note, refused, went)
    ready = {k for k, p in world.characters.items() if party.willing(p, limits[0])}
    met = {_bare(i.name): i for i in update.dealt_with_player}
    listed = {_bare(p.name) for p in update.people} | {_bare(p.same_as) for p in update.people}
    left_out = [PersonChange(name=i.name, here=True) for name, i in met.items() if name not in listed]
    named = _names_told(world, update, passage, player_name)
    for proposal in [*update.people, *left_out]:
        meeting = met.get(_bare(proposal.name)) or met.get(_bare(proposal.same_as))
        if meeting and not quoted(meeting.quote):
            refused.append(f"{meeting.name}: the passage doesn't show them dealing with you")
            meeting = None
        if not proposal.new_name and (key := find_person(world, proposal.name)):
            proposal.new_name = named.get(key, "")
        size = len(world.characters)
        _apply_person(world, proposal, meeting, text, player_name, struck, new_cards and not _pack(proposal.name, passage) and not HEARD.search(proposal.name), note, refused)
        if proposal.wears.strip():
            if plain(proposal.name) in (plain(player_name), "you"):
                update.player_wears, update.player_wears_quote = update.player_wears or proposal.wears, update.player_wears_quote or proposal.wears_quote
            elif key := find_person(world, proposal.name):
                _apply_clothes(world.characters[key], key, proposal.wears, proposal.wears_quote, quoted, passage, note, refused, len(world.characters) > size and not world.characters[key].world_card)
        if proposal.looks_now.strip():
            if plain(proposal.name) in (plain(player_name), "you"):
                update.player_looks, update.player_looks_quote = update.player_looks or proposal.looks_now, update.player_looks_quote or proposal.looks_quote
            elif (key := find_person(world, proposal.name)) and len(world.characters) == size:  # somebody new has no old looks
                _apply_looks(world.characters[key], key, proposal.looks_now, proposal.looks_quote, quoted, passage, note, refused)
    if update.player_wears.strip():
        _apply_clothes(world.player, "player", update.player_wears, update.player_wears_quote, quoted, passage, note, refused)
    if update.player_looks.strip():
        _apply_looks(world.player, "player", update.player_looks, update.player_looks_quote, quoted, passage, note, refused)

    # Models often tell a death in words but leave the person's record alive.
    for key, person in world.characters.items():
        about = [i.what_happened for i in update.dealt_with_player if _find({key: person}, i.name)]
        if person.alive and (_told_dead(person, f"{update.event}\n{told}") or any(_told_dead(person, line, own=True) for line in about)):
            _die(world, key, struck, note, refused)

    _apply_party(world, update.party, limits, note, refused, minds or {})
    if bonded:
        _apply_bonds(world, update, met, player_name, passage, roll, minds or {}, note, refused)
    if len(party.members(world)) < limits[1]:
        for key, person in world.characters.items():
            if key not in ready and person.here and person.loyalty is None and party.willing(person, limits[0]) and person.relationship > 0:
                note(f"{person.name} would join your party now, if you asked", character=key)

    for opened in update.unpacked:
        _unpack(world, opened, update, text, note, refused)
    for item in update.items_gained:
        if world._atlas and (id_ := world._atlas.find("item", item.name)):
            card = world._atlas.cards[id_]
            item.description = item.description or card["summary"]
        if not quoted(item.quote):
            refused.append(f"{item.name} was never received")
            continue
        key = _find(world.inventory, item.name)
        if key:
            world.inventory[key].count += item.count
        else:
            rules = (world._atlas.data(world._atlas.find("item", item.name) or "").get("rules") or {}).get(world.rules_mode) if world._atlas else None
            world.inventory[new_id()] = Item(name=item.name.strip(), count=item.count, description=item.description,
                                             **{k: str(v) for k, v in (rules or {}).items() if k in ("ref", "magic")})
        for person in world.characters.values():  # it changed hands
            if person.here and (held := _find(person.inventory, item.name)):
                _take(person.inventory, held, item.count)
                break
        note(f"Gained {_amount(item)}", character="player")
    for item in update.items_lost:
        key = _find(world.inventory, item.name)
        if key is None or not quoted(item.quote):
            refused.append(f"{item.name} wasn't given up")
            continue
        thing, had = world.inventory[key], world.inventory[key].count
        _take(world.inventory, key, item.count)
        note(f"Lost {_amount(item)}", character="player")
        if to := _given_to(world, thing.name, item.quote, update):
            world.characters[to].inventory[new_id()] = Item(name=thing.name, count=min(item.count, had), description=thing.description)
            note(f"{world.characters[to].name} carries {thing.name}", character=to)
    if update.money_change:
        if not quoted(update.money_quote) or world.money + update.money_change < 0:
            refused.append(f"{update.money_change:+d} coins isn't backed by the passage")
        else:
            world.money += update.money_change
            note(f"{update.money_change:+d} coins", character="player")

    from .matter import tick_off  # it needs the world itself
    for quest in update.quests:
        giver = world.characters[k].name if (k := find_person(world, quest.giver)) else ""
        people = [world.characters[k].name for n in quest.people if (k := _find(world.characters, n))]
        people = list(dict.fromkeys([*([giver] if giver else []), *people]))
        key = find_quest(world, quest)
        if key is None and asked and giver and quest.status == "active":
            quest.status = "available"
        if key is None:
            if world._atlas and (id_ := world._atlas.find("quest", quest.name)):
                record = world.quests[world._atlas.bring(world, id_)]
                record.status, record.giver, record.reward = quest.status, record.giver or giver, record.reward or quest.reward
            else:
                world.quests[new_id()] = Quest(**{**quest.model_dump(), "giver": giver, "people": people, "done": []})
            offered = f"{giver} asks for your help" if giver else "You could take on a quest"
            note(f"{offered}: {quest.name}" if quest.status == "available" else f"New quest: {quest.name}", character="player")
        else:
            quest_now = world.quests[key]
            quest_now.objective = quest_now.objective or quest.objective  # what somebody says about it later doesn't change what was asked
            for step in tick_off(quest_now, quest.done, text):
                note(f"Done: {step}", character="player")
            quest_now.people += [n for n in people if n not in quest_now.people]
            quest_now.giver, quest_now.reward = quest_now.giver or giver, quest.reward or quest_now.reward
            # Talking again about what was settled doesn't open it anew.
            if quest_now.status not in (quest.status, "completed") and quest.status != "available":  # a finished quest isn't earned twice
                quest_now.status = quest.status
                if quest.status == "completed" and world.rules_mode != "none":
                    world.milestones += 1
                    from .systems import ENGINES
                    for mode, rules in ENGINES.items():
                        if (sheet := getattr(world.sheet, mode)).class_id:
                            rules.quest_done(sheet) if hasattr(rules, "quest_done") else setattr(sheet, "xp", sheet.xp + rules.quest_xp(sheet.level))
                note(f"{'Quest taken on' if quest.status == 'active' else f'Quest {quest.status}'}: {quest_now.name}", character="player")
    for proposal in update.factions:
        key = _find(world.factions, proposal.name)
        if key is None:
            if world._atlas and (id_ := world._atlas.find("faction", proposal.name)):
                key = world._atlas.bring(world, id_)
            else:
                key = new_id()
                world.factions[key] = Faction(name=proposal.name, description=proposal.description)
            note(f"New faction: {proposal.name}")
        if proposal.standing_change:
            faction = world.factions[key]
            faction.standing = max(-100, min(100, faction.standing + proposal.standing_change))
            note(f"{faction.name}: standing {proposal.standing_change:+d}")

    if world._atlas and isinstance(update, LivingUpdate):
        _apply_facts(world, update, quoted, note, refused, passage)
    if known is not None and isinstance(update, Lasting):
        apply_lasting(world, update, known, passage, player_name, entry, note, refused, unlucky=unlucky, began=began)

    conditions = world.current_sheet.conditions
    for name in update.conditions_gained:
        name = _condition(name)
        if not name or name in conditions:
            continue
        if hurt or _written(name, told) or (world.rules_mode == "none" and _backed(name, text)):
            conditions.append(name)
            note(f"You are {name}", character="player", part="conditions")
        else:
            refused.append(f"“{name}” didn't come from a roll")
    for name in update.conditions_ended:
        if name.strip().lower() in conditions:
            conditions.remove(name.strip().lower())
            note(f"No longer {name.strip().lower()}", character="player", part="conditions")
    return changes, refused


def _apply_facts(world: World, update: LivingUpdate, quoted, note, refused: list[str], passage: str) -> None:
    from .matter import gives_away
    for fact in update.discoveries[:2]:
        name = _short(fact.name, 80)
        if not name or not fact.fact.strip() or any(world._atlas.find(t, name) for t in world._atlas.by_type) or _find(world.found, name) \
                or _find(world.locations, name) or _find(world.characters, name) or _find(world.factions, name):
            continue
        if not quoted(fact.quote):
            refused.append(f"{name} isn't in the passage")
            continue
        if gives_away(world, fact.fact, passage):
            continue
        if _supposed(fact.quote, passage):
            refused.append(f"{name} is only what somebody supposes")
            continue
        world.found[new_id()] = Found(type=fact.type, name=name, fact=_short(fact.fact, 600))
        note(f"Learned about the world: {name}")
    for name in update.events_happened:
        id_ = world._atlas.find("event", name)
        if id_ and id_ not in world.happened:
            world.happened.append(id_)
            note(f"It happened: {world._atlas.name(id_)}")


HEARD = re.compile(r"\b(?:voices?|footsteps|shouts?|whispers?|screams?|laughter)(?:\W*$| (?:behind|from|in|inside|on|over|outside|through)\b)", re.I)  # nobody has seen them yet, so there is nothing to put on a card
SUPPOSED = re.compile(r"\b(?:I (?:\w+ )?(?:assumed?|think|thought|guess(?:ed)?|suppose[d]?|believed?|suspect(?:ed)?|bet|imagined?)|maybe|perhaps|probably|possibly|might|must have|I(?:'m|’m| am) not sure)\b", re.I)


def _supposed(quote: str, passage: str) -> bool:
    """Is it only what somebody in the story supposes?"""
    q = plain(quote)
    return any(q in plain(said) and SUPPOSED.search(said) for said in quotes(passage))


def _given_to(world: World, item: str, quote: str, update: WorldUpdate) -> str | None:
    """Who has now what the player gave away, if the notes of this turn make it plain."""
    met = {k: i for i in update.dealt_with_player if (k := find_person(world, i.name)) and world.characters[k].here and world.characters[k].alive}
    words = {w for w in plain(item).split() if len(w) > 2}
    handed = [k for k, i in met.items() if words & set(plain(i.what_happened).split())] or [k for k in met if mentioned(world.characters[k].name, quote)]
    if not handed and len(met) == 1 and re.search(r"\b(give|gave|hand|pass|offer|trade|swap|press|return|sell|sold)", quote, re.I):
        handed = list(met)
    return handed[0] if len(handed) == 1 and _find(world.characters[handed[0]].inventory, item) is None else None


def mentioned(name: str, text: str) -> bool:
    """Does one of the telling words of this name stand in the text?"""
    said = set(plain(text).split())
    return any(w in said for w in _bare(name).split() if len(w) > 2 and w not in ("unnamed", "old", "young", "the"))


def awake_here(world: World) -> list[str]:
    """Who is with the player and could see and hear what happens."""
    return [p.name for p in world.characters.values() if p.here and p.alive and p.health != "down" and not any(re.search(r"asleep|sleeping|unconscious", c, re.I) for c in p.conditions)]


def apply_lasting(world: World, update, known: list[str], passage: str, player_name: str, entry: int, note, refused: list[str], at: int | None = None, there: list[str] | None = None, most: int = A_REPLY, unlucky: str = "", began: str = "") -> None:
    """Checks what the helper found and saves it. `at` and `there`, for an old part of the story: when it was, and who was with the player.
    `began`: how the story began, for its first reply. Only something private is taken from it."""
    from .memory import words  # it needs the world itself
    from .chance import rests_on
    from .matter import gives_away
    text, start, at = plain(passage), plain(began), world.now if at is None else at
    # Models shorten long quotes with dots; one real piece is enough.
    quoted = lambda q, source=text: any(len(p := plain(part)) >= 6 and p in source for part in re.split(r"\.\.\.|…", q))  # noqa: E731
    present = awake_here(world) if there is None else there

    def add(kind: str, told: str, known_by: list[str] | None = None, **more) -> str:
        id_ = new_id()
        world.facts[id_] = Fact(kind=kind, text=sentence(_short(told, 300)), at=at, known_by=present if known_by is None else known_by, state="open" if kind in TO_SETTLE else "true", source=entry, **more)
        return id_

    for change_ in update.facts_changed:
        fact = world.facts.get(known[change_.number - 1]) if 0 < change_.number <= len(known) else None
        if not fact or not fact.live:
            continue
        if not quoted(change_.quote):
            refused.append(f"“{fact.text}” is still so, because the passage doesn't show the change")
            continue
        now = change_.instead.strip() if change_.how == "replaced" else ""
        if now and (words(now) == words(fact.text) or gives_away(world, now, passage)):
            continue
        fact.state, fact.ended = change_.how if fact.state == "open" else "replaced", at
        if now:
            fact.replaced_by = add(fact.kind, now, who=list(fact.who), where=fact.where, other_words=list(fact.other_words), quote=_short(change_.quote, 160))
            note(f"No longer so: {fact.text} Now: {world.facts[fact.replaced_by].text}")
        else:
            note(f"{'Settled' if fact.state == 'settled' else 'No longer so'}: {fact.text}")
    for told_ in getattr(update, "facts_told", []):
        fact = world.facts.get(known[told_.number - 1]) if 0 < told_.number <= len(known) else None
        key = find_person(world, told_.name)
        if fact and key and quoted(told_.quote) and world.characters[key].name not in fact.known_by and EVERYONE not in fact.known_by:
            fact.known_by.append(world.characters[key].name)
            note(f"{world.characters[key].name} now knows: {fact.text}")
    apart = []  # what passed the others by: (its words, who knows it, what the helper said)
    for secret in getattr(update, "private", [])[:A_REPLY]:
        if len(about := words(secret.what) - words(player_name)) < 2 or is_empty(secret.what):
            continue
        first = find_person(world, secret.what.split()[0].removesuffix("'s"))
        if first and world.characters[first].here and world.characters[first].name in (world.characters[k].name for n in secret.known_to if (k := find_person(world, n))) and not mentioned(player_name, secret.what):
            continue  # what somebody else keeps to themself is not known to the player
        if gives_away(world, secret.what, f"{passage}\n{began}"):
            continue  # not even listed as refused, because the player reads that list
        if not (quoted(secret.quote) and about & words(passage) or start and quoted(secret.quote, start) and about & words(began)):
            refused.append(f"“{_short(secret.what, 120)}” isn't in the passage")
            continue
        knows = [world.characters[k].name if (k := find_person(world, n)) else _short(n, 60) if mentioned(n, f"{passage}\n{began}") else "" for n in secret.known_to]  # somebody may have no card yet
        apart.append((about, [n for n in dict.fromkeys(knows) if n and plain(n) != plain(player_name)], secret))
    added = 0
    for new in update.facts_new:
        told = " ".join(new.fact.split())
        about = words(told) - words(player_name)
        if not told or len(about) < 2 or added == most:
            continue
        if any(len(about & (old := words(f.text) - words(player_name))) > (0.7 if f.live else 0.9) * min(len(about), len(old) or 1) for f in world.facts.values()):
            continue  # known already
        if gives_away(world, told, passage):
            continue  # not even listed as refused, because the player reads that list
        if gives_away(world, new.reason, passage):
            new.reason = ""
        if new.kind in ("other", "rule") and rests_on(f"{told} {new.quote}", unlucky, [player_name, *(p.name for p in world.characters.values())]):
            refused.append(f"“{_short(told, 120)}” only tells how a roll failed")
            continue
        if not quoted(new.quote) or not about & words(passage):
            refused.append(f"“{_short(told, 120)}” isn't in the passage")
            continue
        who = [world.characters[k].name if (k := find_person(world, n)) else _short(n, 60) for n in new.who if n.strip() and plain(n) not in (plain(player_name), *plain(player_name).split()[:1], "you", "player")]
        who = [n for n in dict.fromkeys(who) if find_person(world, n) or mentioned(n, passage)]
        people = [p.name for p in world.characters.values()]
        if not lasts(new.kind, told, [player_name, *(n for n in (*who, *people) if not descriptive(n)), *(f.name for f in world.factions.values())], people):
            continue
        place = world.locations[k].name if (k := _find(world.locations, new.where)) else _known(_short(new.where, 80))
        spare = [w for x in new.other_words[:8] if (w := " ".join(x.split()).strip(".,")[:30])]
        same = next((a for a in apart if len(about & a[0]) >= 0.5 * min(len(about), len(a[0])) or plain(new.quote) == plain(a[2].quote)), None)
        if same:  # a promise made in a message is a promise, but only those two know it
            apart.remove(same)
        id_ = add(new.kind, told, same and same[1], who=who[:6], where=place, reason=_known(_short(new.reason, 120)), other_words=spare, quote=_short(new.quote, 160))
        added += 1
        note(f"To remember: {world.facts[id_].text}")
    for about, knows, secret in apart:
        if any(len(about & (words(f.text) - words(player_name))) > 0.7 * len(about) for f in world.facts.values()):
            continue
        id_ = add("private", " ".join(secret.what.split()), knows, who=knows[:6], quote=_short(secret.quote, 160))
        note(f"Only {' and '.join([*knows, player_name])} know{'' if knows else 's'}: {world.facts[id_].text}")


def _names_told(world: World, update: WorldUpdate, passage: str, player_name: str) -> dict[str, str]:
    """{card without a name: the name the notes of this turn use for them}"""
    taken = {w for n in (player_name, *(p.name for p in world.characters.values()), *(p.name for p in world.locations.values()), *(f.name for f in world.factions.values()))
             for w in re.findall(r"\w+", n.casefold())}
    found = {}
    for meeting in update.dealt_with_player:
        key = find_person(world, meeting.name)
        if key and descriptive(world.characters[key].name) and (name := told_name(world.characters[key].name, meeting.what_happened, passage, taken)):
            found[key] = name
    return {k: n for k, n in found.items() if list(found.values()).count(n) == 1}


def _unpack(world: World, opened: Unpacked, update: WorldUpdate, text: str, note, refused: list[str]) -> None:
    """A bundle turns into the things that were in it."""
    key = _find(world.inventory, opened.container)
    if key is None:  # "the oilcloth bundle" for "Bundle of objects wrapped in oilcloth"
        words = {w for w in plain(opened.container).split() if len(w) > 3}
        alike = [k for k, i in world.inventory.items() if words & set(plain(i.name).split())]
        key = alike[0] if len(alike) == 1 else None
    if key is None:
        refused.append(f"{opened.container} isn't something you carry")
        return
    whole = world.inventory[key]
    inside = []
    for thing in opened.contents:
        name = thing.name.strip()
        if not name or _find({key: whole}, name) or _find(world.inventory, name):
            continue
        if _backed(name, text):
            inside.append(thing)
        else:
            refused.append(f"{name} isn't in the passage")
    if not inside:
        return
    for thing in inside:
        world.inventory[new_id()] = Item(name=thing.name.strip(), count=thing.count, description=thing.description.strip())
    # Models like to keep the empty paper. A backpack or a chest stays, whatever they say.
    if re.search(r"\b(bundles?|parcels?|packages?|packets?|wrapp\w+)\b", plain(whole.name)) or not (
            opened.container_stays or re.search(r"\b(\w*packs?|bags?|satchel|pouch|chest|box|case|purse|sack|quiver)\b", plain(whole.name))):
        _take(world.inventory, key, 1)
    names = {_bare(t.name) for t in inside}
    update.items_gained = [i for i in update.items_gained if _bare(i.name) not in names]
    update.items_lost = [i for i in update.items_lost if _find({key: whole}, i.name) is None]
    note(f"Unpacked {whole.name}: {', '.join(t.name.strip() for t in inside)}", character="player")


def same_place(one: str, other: str) -> bool:
    return _bare(one) == _bare(other)


def _only_near(world: World, key: str, text: str) -> bool:
    """A place of the world where nobody has been, and which the text doesn't name either."""
    there = world.locations[key]
    if there is world.place or not there.world_card or there.seen is not None:
        return False
    known = {*plain(world.place.name).split()}
    return not _backed(" ".join(w for w in plain(there.name).split() if w not in known), text)


def stays_put(world: World, update: WorldUpdate, text: str) -> bool:
    """Would this update leave the player where they are?"""
    if not update.location or not _known(update.location.name):
        return True
    after = world.model_copy(deep=True)
    _apply_place(after, update.model_copy(deep=True), plain(text), lambda *_, **__: None, [])
    return after.location == world.location


def _apply_place(world: World, update: WorldUpdate, text: str, note, refused: list[str], went: str = "") -> None:
    """`went`: "went" or "narrowed", see whereabouts.py. Then it is certain that they are in another place or in one spot of this one, so a name that only looks like the old place is a new one."""
    proposal = update.location
    if not proposal or not _known(proposal.name):
        return
    proposal.name = re.sub(r"\s*\(.*?\)", "", proposal.name).strip() or proposal.name.strip()
    key = _find(world.locations, proposal.name)
    if went and key and world.locations[key] is world.place and not same_place(proposal.name, world.place.name):
        key = None  # "Harbor office" is not "Harbor"
    if key is None and world._atlas and (id_ := world._atlas.find("location", proposal.name, world._atlas.here(world))):
        key = world._atlas.bring(world, id_)
    if key and world.place and not went and _only_near(world, key, text):
        # The list of what is near also tempts models to name a place nobody has gone to.
        refused.append(f"being at {world.locations[key].name} isn't in the passage")
        key = next(k for k, p in world.locations.items() if p is world.place)
    if key is None:
        key = new_id()
        around = _find(world.locations, proposal.inside)
        known = world._atlas.find("location", proposal.inside, world._atlas.here(world)) if world._atlas and not around else None
        inside = world.locations[around].name if around else world._atlas.name(known) if known else world.place.inside or ("" if went == "went" else world.place.name) if world.place else ""
        world.locations[key] = Place(name=proposal.name.strip(), inside="" if plain(inside) == plain(proposal.name) else inside)
        note(f"New place: {proposal.name.strip()}", location=key)
    place = world.locations[key]
    if world.location != place.name:
        if place.seen is not None and world.now - place.seen > 360:
            # Hours later the weather has moved on; don't show the old one as if it were now.
            place.weather = place.temperature = place.light = place.happening = ""
        before, world.location = world.location, place.name
        for person in world.characters.values():
            if went == "narrowed":  # nobody went anywhere, so whoever is there stays
                person.location = place.name if person.here else person.location
                continue
            # Others who came along are listed in this same update; so are companions who stayed behind.
            waiting = person.order.kind == "wait"
            person.here = person.companion and person.alive and (not waiting or (person.location or before or place.name) == place.name)
            if person.companion and not person.here:
                person.location = person.location or before
            if person.here and waiting:
                person.order = party.Order()
            if person.here:
                person.location = place.name
        note(f"Now at {place.name}", location=key, character="player")
    for field in ("description", "looks"):
        # Fill gaps only: what the player reads or edits stays as it is.
        if not getattr(place, field):
            setattr(place, field, _known(getattr(proposal, field)))
    place.happening = _short(_known(proposal.happening)) or place.happening
    for field in ("terrain", "things", "weather", "temperature", "light", "hazards"):
        value, old = _known(getattr(proposal, field)), getattr(place, field)
        # Many write "none" for "nothing to report", so the passage has to speak of that danger.
        if field == "hazards" and old and re.match(r"\W*(none|gone|over|no longer)\b", getattr(proposal, field), re.I) and _backed(old, text):
            place.hazards = ""
            note(f"{place.name}: no longer {old}", location=key)
            continue
        if not value or plain(value) == plain(old) or (old and field in ("terrain", "things")):
            continue
        if not _backed(value, text):
            refused.append(f"{field} “{value}” isn't in the passage")
            continue
        setattr(place, field, value)
        note(f"{place.name}: {field} {value}" if field != "things" else f"{place.name}: there is {value}", location=key)
    for name in proposal.connections:
        name = re.sub(r"\s*\(.*?\)", "", name).strip()
        known = _find(world.locations, name)
        if not known and world._atlas and (id_ := world._atlas.find("location", name, world._atlas.here(world))):
            known, name = id_, world._atlas.name(id_)
        elif known:
            name = world.locations[known].name
        if name and name != place.name and name not in place.connections:
            if known or _backed(name, text):
                place.connections.append(name)
                note(f"{place.name}: a way to {name}", location=key)
    place.seen = world.now
    if event := _short(update.event):
        place.past = [*place.past, f"{world.clock()}: {event}"][-PAST:]
        note(event, location=key, event=True)


def _apply_person(world: World, proposal: PersonChange, met: Interaction | None, text: str, player_name: str, struck: tuple[str, ...], new_cards: bool, note, refused: list[str]) -> None:
    name = proposal.name.strip()
    if not name or plain(name) in (plain(player_name), "you") or plain(player_name).startswith(plain(name) + " "):
        return
    look = meet if met or proposal.here else find_person
    size = len(world.characters)
    key = look(world, name) or (look(world, proposal.same_as) if proposal.same_as.strip() else None)
    called = " ".join(proposal.new_name.split())
    called = called if called and not descriptive(called) and all(w in text.split() for w in plain(called).split()) else ""
    # Two cards for one person: "Unnamed general" and, since he told his name, "Thalendril".
    other = next((k for n in (called, proposal.same_as) if n.strip() and (k := _find(world.characters, n)) and k != key), None) if key else None
    if other and not differ(world.characters[key], world.characters[other]):
        nameless, known = (key, other) if descriptive(world.characters[key].name) else (other, key)
        if descriptive(world.characters[nameless].name) and not descriptive(world.characters[known].name):
            old, called = world.characters[nameless].name, world.characters[known].name
            world.merge(nameless, known)
            _call(world, nameless, called)
            note(f"{old} is {called}", character=nameless)
            key, name, called = nameless, called, ""
    if len(world.characters) > size:
        note(f"New character: {world.characters[key].name}", character=key)
    if key is None:
        # Only people who deal with the player get a card. Everyone else lives in the story text.
        if not new_cards or not met:
            return
        if not any(word in text.split() for word in plain(name).split() if len(word) > 2):
            refused.append(f"{name} isn't in the passage")
            return
        key = new_id()
        world.characters[key] = Person(name=name, card="pending")
        note(f"New character: {name}", character=key)
    person = world.characters[key]
    if _find({key: person}, name) is None:
        # Known by a description until now, or going by another name.
        if descriptive(person.name) and not descriptive(name):
            called = called or name
        else:
            person.aliases.append(name)
    if called and descriptive(person.name) and "name" not in person.own and _find(world.characters, called) in (None, key):
        old = person.name
        _call(world, key, called)
        note(f"{old} is {called}", character=key)
    if met:
        summary = _short(met.what_happened) or met.how
        person.dealings += 1
        person.meetings = [*person.meetings, f"{world.clock()}, {world.location or 'place unknown'}: {summary}"][-MEETINGS:]
        note(f"{person.name}: {summary}", character=key)
    for field in ("looks", "faction", "race", "sex"):
        if not getattr(person, field) and field not in person.own:
            setattr(person, field, _known(getattr(proposal, field)))
    guess(person)
    if proposal.threat:
        world.give_stats(person, proposal.threat)
    # Some models write a death down as a condition instead.
    dead = lambda c: _condition(c) in ("dead", "killed", "slain", "deceased")  # noqa: E731
    fallen = any(map(dead, [*person.conditions, *(proposal.conditions or [])]))
    person.conditions = [c for c in person.conditions if not dead(c)]
    if proposal.conditions is not None:
        proposal.conditions = [c for c in proposal.conditions if not dead(c) and _condition(c) not in (("unhurt", "down") if world.rules_mode == "none" else ("hurt", "unhurt", "badly hurt", "down"))]
    if person.alive and (fallen or not proposal.alive):
        _die(world, key, struck, note, refused)
    if proposal.relationship_change and not bonds.on(world):
        before = person.relationship
        person.relationship = max(-100, min(100, before + proposal.relationship_change))
        reason = _short(proposal.relationship_reason, 120)
        line = f"relationship {person.relationship - before:+d}" + (f", {reason}" if reason else "")
        if reason:
            person.relationship_reasons = "\n".join([
                *person.relationship_reasons.splitlines()[-9:], f"{person.relationship - before:+d}: {reason}"])
        note(f"{person.name}: {line}", character=key)
    if proposal.secret_revealed and person.secrets and not person.secrets_known:
        person.secrets_known = True
        note(f"You learned {person.name}'s secret", character=key)
    for item in proposal.carries:
        item = item.strip()
        if not item or _find(person.inventory, item):
            continue
        if _backed(item, text):
            person.inventory[new_id()] = Item(name=item)
            note(f"{person.name} carries {item}", character=key)
        else:
            refused.append(f"{person.name}'s {item} isn't in the passage")
    if proposal.conditions is not None:
        wanted = list(dict.fromkeys(filter(None, map(_condition, proposal.conditions))))
        person.conditions = [_condition(c) for c in person.conditions]
        for gone in [c for c in person.conditions if c not in wanted]:
            person.conditions.remove(gone)
            note(f"{person.name} is no longer {gone}", character=key, part="conditions")
        for new in wanted:
            if new in person.conditions:
                continue
            if _backed(new, text):
                person.conditions.append(new)
                note(f"{person.name} is {new}", character=key, part="conditions")
            else:
                refused.append(f"{person.name} being {new} isn't in the passage")
    person.here = proposal.here
    if proposal.here:
        person.location = world.location


def _apply_clothes(card: Person | PlayerDetails, key: str, wears: str, quote: str, quoted, passage: str, note, refused: list[str], new: bool = False) -> None:
    """They keep on what the story last put on them, until it says otherwise."""
    name = "" if key == "player" else card.name
    try:
        now = clothes.understood(_known(wears), quote, card, passage)
    except ValueError as exc:
        refused.append(f"{f'{name} wearing' if name else 'You wearing'} “{_short(wears, 80)}” {exc}")
        return
    if now is None:
        return
    if not quoted(quote):
        refused.append(f"{name or 'You'} changing clothes isn't in the passage")
        return
    if new and now != "nothing":  # nobody knows yet what else they would wear
        card.usual_clothes = card.usual_clothes or now
        return
    card.wears = now
    if now:
        note(f"{name} now wears: {now}" if name else f"You now wear: {now}", character=key, part="wears")
    else:
        note(f"{name} is back in their usual clothes" if name else "You are back in your usual clothes", character=key, part="wears")


def _apply_looks(card: Person | PlayerDetails, key: str, said: str, quote: str, quoted, passage: str, note, refused: list[str]) -> None:
    """A lasting change of the body goes on the card at once, also where the player wrote the looks."""
    name = "" if key == "player" else card.name
    if not (said := _known(said)):
        return
    if not quoted(quote):
        refused.append(f"{name or 'You'} looking different isn't in the passage")
        return
    try:
        now = looks.understood(said, quote, card, passage)
    except ValueError as exc:
        refused.append(f"{f'{name} looking' if name else 'You looking'} “{_short(said, 80)}” {exc}")
        return
    if now is None:
        return
    card.looks, gone = now
    if name:
        card.looks_gone = gone
    note(f"{name} now looks: {card.looks}" if name else f"You now look: {card.looks}", character=key, part="looks")


def _apply_party(world: World, proposals: list[PartyChange], limits: tuple[int, int], note, refused: list[str], minds: dict) -> None:
    for proposal in proposals:
        if (key := find_person(world, proposal.name)) is None:
            continue
        person, mind = world.characters[key], minds.get(key)
        if mind and not person.companion:
            continue  # they have just left
        if proposal.joined and not person.companion and person.alive:
            if not party.willing(person, limits[0]):
                refused.append(f"{person.name} isn't ready to join your party")
            elif len(party.members(world)) >= limits[1]:
                refused.append(f"{person.name} can't join, your party is full")
            else:
                party.join(person)
                world.out_of_fight(key)
                note(f"{person.name} joined your party", character=key)
            continue
        if not person.companion:
            continue
        if proposal.left:
            party.leave(person)
            person.loyalty = None
            note(f"{person.name} left your party", character=key)
            continue
        if (told := _short(proposal.new_order, 120).rstrip(".")) and not world.fight_round and not (mind and mind["told"]):
            if plain(told) in ("none", "no order", "no orders"):
                person.order = Order()
            else:
                waits = re.search(r"\b(wait|stay|remain)\b|\buntil\b.*\b(back|returns?)\b", told, re.I) and not re.search(r"\b(close|near|with|beside|together)\b", told, re.I)
                person.order = Order(kind="wait", text=told, weighed=True) if waits else Order(kind="other", text=told, weighed=True)
        if (proposal.loyalty_change or proposal.unforgivable) and not mind:
            _move_loyalty(world, key, proposal.loyalty_change, proposal.unforgivable and proposal.loyalty_change <= 0, _short(proposal.reason, 120), note)


HELD_AGAINST = -8  # loyalty a member of the party loses with each grudge


def _apply_bonds(world: World, update: WorldUpdate, met: dict, player_name: str, passage: str, roll: dict | None, minds: dict, note, refused: list[str]) -> None:
    """What the moments of this passage change between the player's character and the others."""
    numbers = world.house("bonds.show", "words") == "numbers"
    seen = {k for name in met if (k := find_person(world, name))} | {k for k, p in world.characters.items() if p.here}
    cross = {k for p in update.party if p.loyalty_change < 0 and (k := find_person(world, p.name))}
    grouped: dict[str, list[bonds.Moment]] = {}
    for m in getattr(update, "moments", []):
        key = None if plain(m.person) in (plain(player_name), "you") else find_person(world, m.person)
        if key in seen and world.characters[key].alive and m.by != "them":  # what they do for the player wins nobody over
            grouped.setdefault(key, []).append(m)
    moods = {k: f.mood for f in getattr(update, "moods", []) if (k := find_person(world, f.person)) in seen}
    steps = [(k, s) for s in getattr(update, "steps", []) if (k := find_person(world, s.person)) in seen and world.characters[k].alive]
    for key in dict.fromkeys([*grouped, *(k for k in seen if world.characters[k].alive)]):
        person = world.characters[key]
        if person.social is None:
            if person.world_card and world._atlas and (own := world._atlas.data(person.world_card).get("social")):
                person.social = bonds.Social(**own)
            elif not person.card:
                person.card = "pending"  # the background writer adds what they are like
        b, tie = bonds.begin(world, person)
        old = bonds.friend_stage(b, world.day, tie.stage)
        lines = []
        asking = any(k == key and s.asked_by == "player" and s.step != "apart" for k, s in steps)
        real = [m for m in grouped.get(key, []) if not bonds.misread(b, m, world.day, asking, f"{person.name} {player_name}")]
        for m in real[:bonds.A_REPLY]:
            what = _short(m.what, 90).rstrip(".")
            if m.kind in bonds.DATA["wrongs"]:
                name, did = bonds.DATA["wrongs"][m.kind]["name"], bonds.wrong(b, m.kind, world.day, what)
            else:
                name, did = bonds.DATA["moments"][m.kind]["name"], bonds.moment(b, m.kind, world.day, bonds.grade(world.rules_mode, roll, m.kind), m.touches if m.touches != "line" else "", m.touches == "line")
            if not did:
                continue
            if moved := did.get("closeness", 0):
                person.relationship_reasons = "\n".join([*person.relationship_reasons.splitlines()[-9:], f"{moved:+d}: {what or name.lower()}"])
            sums = ", ".join(f"{k} {did[k]:+d}" for k in ("closeness", "trust", "attraction", "tension") if did.get(k))
            lines.append(f"{name}{f', {what}' if what else ''}" + (f" ({sums})" if numbers and sums else "") + (f". They forgive you: {did['forgiven']}" if did.get("forgiven") else ""))
        worse = len(b.grudges) > len(tie.grudges)
        if key in moods and not (worse and bonds.DATA["moods"][moods[key]]["closeness"] > 1):  # nobody is playful about a fresh wound
            b.mood = moods[key]
        for step in [s for k, s in steps if k == key][:1]:
            lines += _take_step(world, person, b, step, refused)
        bonds.keep(world, person, b, tie)
        if lines:  # one line each, so that undoing it takes back all of it
            note(f"{person.name}: {'; '.join(lines)}", character=key)
        now, order = person.bond.stage, [s["id"] for s in bonds.FRIENDS]
        if now != old:
            closer = order.index(now) > order.index(old)
            note(f"{person.name}: {bonds.STAGES[now]['name'].lower()} {'now' if closer else 'again, no more than that'}", character=key)
        if worse and person.companion and key not in cross and key not in minds:
            _move_loyalty(world, key, HELD_AGAINST, False, b.grudges[-1], note)
    if bonds.everyday(world) and not world.fight and not world.fight_round:
        bonds.live(world, [*bonds.named(passage), *getattr(update, "activities", [])], getattr(update, "project", "") or passage.split("\n")[0], bool(grouped), note)


def _take_step(world: World, person: Person, b: bonds.Bond, step: bonds.Step, refused: list[str]) -> list[str]:
    """Someone asked to be together, or ended it. The numbers have to allow it, and both have to want it."""
    if step.step == "apart":
        if not b.romance:
            return []
        b.romance, b.answered = "", {s["id"]: world.day for s in bonds.ROMANCE}
        return ["You are no longer together"]
    if b.romance == step.step:
        return []
    name = bonds.STAGES[step.step]["name"].lower()
    if step.asked_by == "player":
        if not step.agreed and bonds.answer(b, step.step, world.day) == "yes":
            b.answered[step.step] = world.day  # the story said no, and that counts
            return ["They said no for now"]
        said = bonds.ask(b, step.step, world.day)
        if said == "yes":
            return [f"The two of you are {name} now"]
        if step.agreed:
            refused.append(f"{person.name} isn't ready for that ({name})")
        return ["You asked again too soon, and they felt pressed" if said == "pressed" else "They said not yet" if said == "not yet" else "They said no"]
    if step.agreed and bonds.offers(b, world.day) == step.step:
        b.romance = step.step
        return [f"The two of you are {name} now"]
    if step.agreed:
        refused.append(f"{person.name} isn't ready for that ({name})")
    return []


def _move_loyalty(world: World, key: str, amount: int, crossed: bool, reason: str, note) -> None:
    person = world.characters[key]
    before = party.stage(person)
    if not (moved := party.shift(person, amount, crossed)):
        return
    if reason:
        person.loyalty_reasons = "\n".join([*person.loyalty_reasons.splitlines()[-9:], reason])
        if moved < 0:
            said = party.telling(plain(reason))
            for thing in [*person.party.objects_to, person.party.leaves_over]:
                if thing and thing not in person.party.known and said & party.telling(plain(thing)):
                    person.party.known.append(thing)
    after = party.stage(person)
    note(f"{person.name}: loyalty {moved:+d}" + (f", {reason}" if reason else ""), character=key)
    if after == "gone":
        party.leave(person)
        note(f"{person.name} left your party", character=key)
    elif after != before:
        note({"uneasy": f"{person.name} is uneasy about following you", "leaving": f"{person.name} thinks about leaving your party",
              "loyal": f"{person.name} trusts you again"}[after] if moved < 0 or after == "loyal" else f"{person.name} is no longer thinking about leaving", character=key)


def _die(world: World, key: str, struck: tuple[str, ...], note, refused: list[str]) -> None:
    person = world.characters[key]
    if key in struck:
        refused.append(f"{person.name} died, but the dice left them standing")
        return
    person.alive = False
    if stats := world.stats_of(person):
        stats.hp = 0
    note(f"{person.name} died", character=key)


UNSURE = re.compile(
    r"\b(not|never|no longer|nearly|almost|if|unless|would|could|might|may|will|wants?|wanted|tries|tried|try|threat\w*|says?|said|tells?|told|asks?|asked|"
    r"claims?|claimed|thinks?|thought|believes?|believed|fears?|feared|hears?|heard|learn\w*|pretend\w*|dream\w*|seems?|seemed|"
    r"looks?|as though|as if|left for)\b|n['’]t\b", re.I)
KILL = r"(?:kill|slay|murder|execut|behead)(?:s|es|ed|e)?|slew|slain"


def _told_dead(person: Person, text: str, own: bool = False) -> bool:
    """Is this person's death stated plainly? `own`: the text is about this person, so "He was killed" counts too."""
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", re.sub(r"[\"“„«][^\"”“»]*[\"”“»]", " ", text)):
        if UNSURE.search(sentence):
            continue
        for name in (person.name, *person.aliases):
            words = re.findall(r"\w+", _bare(name))
            if not words:
                continue
            who = rf"(?:(?:the|a|an|{'|'.join(map(re.escape, words))})\s+)*{re.escape(words[-1])}\b(?!['’]|\s+(?:and|or)\b)"
            fate = rf"(?:(?:is|was|gets?|got|falls?|fell|lies?|lay|drops?|dropped)\s+(?:\w+ly\s+)?(?:dead|{KILL})|dies|died)\b"
            found = [rf"\b(?:{KILL})\s+{who}", rf"\b{who},?\s+(?:then\s+)?{fate}"]
            if own and not re.search(r"\b(?:who|whose|his|her|their)\b", sentence, re.I) and re.match(rf"\W*(?:he|she|they|{who})\b", sentence, re.I):
                found.append(rf"(?:^\W*(?:he|she|they)|\b(?:but|and|then))\s+(?:then\s+)?{fate}")
            if any(re.search(p, sentence, re.I) for p in found):
                return True
    return False


def _written(condition: str, told: str) -> bool:
    """Did the player write this state into the story, in these or similar words?"""
    words = plain(told).split()
    injured = any(map(INJURED.match, words))
    parts = [p for p in plain(condition).split() if len(p) > 2]
    return bool(parts) and all((injured and INJURED.match(p)) or any(w.startswith(p[:4]) for w in words) for p in parts)


def _pack(name: str, passage: str) -> bool:
    """ "The wolves" are a pack, not somebody. "Marcus" also ends in s, but is never written small."""
    last = plain(name).split()[-1:] or [""]
    return last[0].endswith("s") and not last[0].endswith("ss") and bool(re.search(rf"\b{re.escape(last[0])}\b", passage))


def _call(world: World, key: str, name: str) -> None:
    """Someone known by a description gets their name. The card is due for an update, since more is known now."""
    person = world.characters[key]
    for quest in world.quests.values():
        quest.people = [name if n == person.name else n for n in quest.people]
        quest.giver = name if quest.giver == person.name else quest.giver
    world.renamed(person.name, name)
    person.aliases = [n for n in dict.fromkeys([*person.aliases, person.name]) if n != name]
    person.name = name
    person.developed = min(person.developed, person.dealings - DEVELOP_AFTER)


def _condition(value: str) -> str:
    """Models write "cut on the arm, bleeding" now and "cut on the arm, wrapped in cloth" next. Only the first part stays."""
    return _short(re.split(r"[,;(]", value)[0], 40).strip().lower()


def _take(items: dict[str, Item], key: str, count: int) -> None:
    if count >= items[key].count:
        del items[key]
    else:
        items[key].count -= count


def _amount(item: ItemChange) -> str:
    return f"{item.count} × {item.name}" if item.count > 1 else item.name


def held(item: Item) -> str:
    return (f"{item.count} × " if item.count > 1 else "") + item.name + (" (in use)" if item.equipped else "")
