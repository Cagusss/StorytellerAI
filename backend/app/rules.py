"""Dice and character sheets. Code decides every result here; models only judge what to roll and tell the outcome.

Two rule sets share one interface. The 5e one uses mechanics from the System Reference Document 5.1 by
Wizards of the Coast LLC, licensed under CC BY 4.0. See the credits in the README for the full attribution.
"""
import random
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Mode = Literal["simple_d20", "dnd5e", "pf2e", "opend6", "cwn", "none"]  # none: a story without any game system
Difficulty = Literal["easy", "medium", "hard", "very hard"]
Edge = Literal["none", "advantage", "disadvantage"]
Danger = Literal["none", "minor", "serious", "deadly"]
Threat = Literal["", "ordinary", "trained", "dangerous", "monstrous"]
Surroundings = Literal["none", "helps", "hinders", "hinders a lot"]
Weapon = Literal["unarmed", "light", "medium", "heavy"]

SIMPLE_SKILLS = {
    "Fighting": "strength", "Shooting": "dexterity", "Athletics": "strength", "Stealth": "dexterity",
    "Perception": "wisdom", "Knowledge": "intelligence", "Craft": "intelligence", "Persuasion": "charisma",
    "Survival": "wisdom", "Magic": "intelligence",
}
ABILITIES = ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")
FIVE_SKILLS = {
    "Acrobatics": "dexterity", "Animal Handling": "wisdom", "Arcana": "intelligence", "Athletics": "strength",
    "Deception": "charisma", "History": "intelligence", "Insight": "wisdom", "Intimidation": "charisma",
    "Investigation": "intelligence", "Medicine": "wisdom", "Nature": "intelligence", "Perception": "wisdom",
    "Performance": "charisma", "Persuasion": "charisma", "Religion": "intelligence", "Sleight of Hand": "dexterity",
    "Stealth": "dexterity", "Survival": "wisdom",
}
PF_SKILLS = {
    "Acrobatics": "dexterity", "Arcana": "intelligence", "Athletics": "strength", "Crafting": "intelligence", "Deception": "charisma", "Diplomacy": "charisma",
    "Intimidation": "charisma", "Medicine": "wisdom", "Nature": "wisdom", "Occultism": "intelligence", "Performance": "charisma", "Religion": "wisdom",
    "Society": "intelligence", "Stealth": "dexterity", "Survival": "wisdom", "Thievery": "dexterity", "Perception": "wisdom",
}
D6_ATTRIBUTES = {
    "agility": ("acrobatics", "brawling", "dodge", "firearms", "flying/0-g", "melee combat", "missile weapons", "riding", "running", "sleight of hand", "throwing"),
    "strength": ("climb/jump", "lift", "stamina", "swim"),
    "mechanical": ("comm", "exoskeleton operation", "gunnery", "navigation", "piloting", "sensors", "shields", "vehicle operation"),
    "knowledge": ("aliens", "astrography", "bureaucracy", "business", "cultures", "intimidation", "languages", "scholar", "security regulations", "streetwise", "survival", "tactics", "willpower"),
    "perception": ("artist", "bargain", "command", "con", "forgery", "gambling", "hide", "investigation", "know-how", "persuasion", "search", "sneak"),
    "technical": ("armor repair", "computer interface/repair", "demolitions", "exoskeleton repair", "firearms repair", "flight systems repair", "gunnery repair", "medicine", "personal equipment repair", "robot interface/repair", "security", "vehicle repair"),
    "metaphysics": ("channel", "sense", "transform"),
}
D6_SKILLS = {s: a for a, names in D6_ATTRIBUTES.items() for s in names}
# Cities Without Number: a check uses whichever of these attributes serves best.
CWN_SKILLS = {
    "administer": ("intelligence", "wisdom"), "connect": ("charisma",), "drive": ("dexterity",), "exert": ("strength", "constitution", "dexterity"), "fix": ("intelligence", "dexterity"), "heal": ("intelligence", "dexterity"),
    "know": ("intelligence",), "lead": ("charisma",), "notice": ("wisdom",), "perform": ("charisma", "dexterity"), "program": ("intelligence",), "punch": ("strength", "dexterity"), "shoot": ("dexterity",),
    "sneak": ("dexterity",), "stab": ("strength", "dexterity"), "survive": ("wisdom", "constitution"), "talk": ("charisma",), "trade": ("charisma", "intelligence"), "work": ("constitution", "wisdom", "intelligence"),
}
SKILL_NAMES = {"simple_d20": SIMPLE_SKILLS, "dnd5e": FIVE_SKILLS, "pf2e": PF_SKILLS, "opend6": D6_SKILLS, "cwn": {s.capitalize(): a[0] for s, a in CWN_SKILLS.items()}, "none": {}}
# With these somebody is talked into something. No other skill decides over a mere question.
INFLUENCE = {"persuasion", "deception", "intimidation", "diplomacy", "performance", "bargain", "con", "command", "talk", "trade", "lead", "connect"}
FIVE_ATTACKS = {"Melee attack": "strength", "Ranged attack": "dexterity", "Spell attack": "intelligence"}
HINDERING = {"poisoned", "frightened", "restrained", "blinded", "prone"}

TARGETS = {"easy": 10, "medium": 13, "hard": 16, "very hard": 20}
DAMAGE = {"minor": (1, 4), "serious": (2, 6), "deadly": (3, 8)}  # number of dice, sides
ENEMY_BONUS = {"minor": 3, "serious": 5, "deadly": 7}
SURROUNDINGS = {"none": 0, "helps": 2, "hinders": -2, "hinders a lot": -4}
WEAPON_DIE = {"unarmed": 3, "light": 6, "medium": 8, "heavy": 12}
# What a threat level means in numbers: level, hit points, defence, attack bonus.
THREATS = {
    "simple_d20": {"ordinary": (1, 6, 10, 2), "trained": (2, 12, 12, 3), "dangerous": (4, 24, 14, 5), "monstrous": (8, 45, 16, 7)},
    "dnd5e": {"ordinary": (1, 5, 10, 2), "trained": (1, 12, 12, 3), "dangerous": (3, 30, 14, 5), "monstrous": (6, 65, 16, 7)},
    "opend6": {"ordinary": (1, 3, 10, 8), "trained": (2, 3, 10, 11), "dangerous": (4, 3, 10, 15), "monstrous": (8, 3, 10, 20)},  # attack in pips: three are a die
    "cwn": {"ordinary": (1, 5, 13, 1), "trained": (1, 6, 16, 1), "dangerous": (3, 14, 15, 4), "monstrous": (8, 38, 18, 10)},  # the same as in packs/cwn/npcs.json
    "pf2e": {"ordinary": (0, 15, 15, 6), "trained": (1, 20, 16, 7), "dangerous": (3, 45, 18, 11), "monstrous": (6, 95, 23, 15)},
}
COST_MARGIN = 2  # missing the target by this much or less still succeeds, at a cost

Hp = Annotated[int, Field(ge=0, le=999)]


class NpcStats(BaseModel):
    """Everyone but the player. `defence` is the armor class under 5e rules. Empty dicts mean "not set"."""

    level: Annotated[int, Field(ge=-1, le=30)] = 1
    hp: Hp = 6
    max_hp: Annotated[int, Field(ge=1, le=999)] = 6
    defence: Annotated[int, Field(ge=1, le=60)] = 10
    attack: Annotated[int, Field(ge=-5, le=50)] = 2
    abilities: dict[str, Annotated[int, Field(ge=1, le=30)]] = {}
    skills: dict[str, Annotated[int, Field(ge=-5, le=60)]] = {}
    # 5e and Pathfinder:
    monster: str = ""  # the creature in the rules these numbers come from; it knows the rest
    kind: str = "humanoid"
    damage: str = ""  # of one attack, such as 1d8+2; empty: the usual for the threat
    damage_type: str = "bludgeoning"
    attacks: Annotated[int, Field(ge=1, le=10)] = 1
    temp_hp: Annotated[int, Field(ge=0)] = 0
    effects: list[dict] = []
    used: dict[str, int] = {}
    dice: dict = {}  # OpenD6: attributes, skills, damage and so on as "3D+1". Cities Without Number: the other numbers of an opponent

    @classmethod
    def for_threat(cls, mode: str, threat: str) -> "NpcStats":
        level, hp, defence, attack = THREATS[mode][threat or "ordinary"]
        return cls(level=level, hp=hp, max_hp=hp, defence=defence, attack=attack)


def convert_npc(old: NpcStats, to: Mode, threat: str) -> NpcStats:
    """Same person under the other rules: the standard numbers for their threat, equally wounded."""
    if not threat:  # set by hand: the closest level
        table = min((t for mode, t in THREATS.items() if mode != to), key=lambda t: min(abs(v[1] - old.max_hp) + abs(v[2] - old.defence) for v in t.values()))
        threat = min(table, key=lambda t: abs(table[t][1] - old.max_hp))
    new = NpcStats.for_threat(to, threat)
    new.hp = _share(old, new.max_hp)
    return new


class SimpleSheet(BaseModel):
    level: Annotated[int, Field(ge=1, le=20)] = 1
    hp: Hp = 12
    max_hp: Annotated[int, Field(ge=1, le=999)] = 12
    skills: dict[str, Annotated[int, Field(ge=-5, le=10)]] = {name: 0 for name in SIMPLE_SKILLS}
    conditions: list[str] = []

    def summary(self) -> str:
        good = ", ".join(f"{k} {v:+d}" for k, v in self.skills.items() if v)
        return _health(self) + (f" Skills: {good}." if good else "")


class FiveSheet(BaseModel):
    """Without a `class_id` this is a plain sheet edited by hand. With one, five/build.py works out the numbers."""

    class_name: str = "Adventurer"
    level: Annotated[int, Field(ge=1, le=20)] = 1
    hp: Hp = 10
    max_hp: Annotated[int, Field(ge=1, le=999)] = 10
    armor_class: Annotated[int, Field(ge=5, le=30)] = 12
    abilities: dict[str, Annotated[int, Field(ge=1, le=30)]] = {name: 12 for name in ABILITIES}
    skills: list[str] = []  # proficiencies
    saves: list[str] = []
    hit_dice: Annotated[int, Field(ge=0, le=20)] = 1
    death_successes: Annotated[int, Field(ge=0, le=3)] = 0
    death_failures: Annotated[int, Field(ge=0, le=3)] = 0
    conditions: list[str] = []
    # Built by the rules:
    class_id: str = ""
    species: str = ""
    background: str = ""
    base: dict[str, Annotated[int, Field(ge=1, le=30)]] = {}  # scores before increases, by short name
    base_from: str = ""  # standard, points, rolled; empty: any numbers
    rolled: list[int] = []
    custom: dict[str, dict] = {}  # an own species or background, used when their id is "custom"
    choices: dict[str, list[str]] = {}
    hp_rolls: list[int] = []  # hit dice rolled at level-ups; empty: the fixed value
    overrides: dict[str, int | list[str]] = {}  # numbers set by hand against the rules
    xp: Annotated[int, Field(ge=0)] = 0
    used: dict[str, int] = {}  # counted abilities already spent
    slots_used: list[int] = [0] * 9  # below zero: extra slots made from sorcery points
    temp_hp: Annotated[int, Field(ge=0)] = 0
    exhaustion: Annotated[int, Field(ge=0, le=6)] = 0
    inspiration: bool = False
    effects: list[dict] = []  # what is going on right now: spells, rage, conditions with an end
    auto_off: list[str] = []  # reactions and rescues the app shouldn't use by itself

    @property
    def proficiency(self) -> int:
        return 2 + (self.level - 1) // 4

    def modifier(self, ability: str) -> int:
        return (self.abilities.get(ability, 10) - 10) // 2

    def summary(self) -> str:
        scores = ", ".join(f"{k[:3].upper()} {v}" for k, v in self.abilities.items())
        going = "; ".join(dict.fromkeys(e["name"] for e in self.effects if not e.get("hidden")))
        extra = f" Going on: {going}." if going else ""
        return f"level {self.level} {self.class_name}, AC {self.armor_class}. {_health(self)}{extra} {scores}." + (
            f" Proficient in {', '.join(self.skills)}." if self.skills else "")


class PfSheet(BaseModel):
    """Pathfinder. Without a `class_id` a plain sheet edited by hand; with one, pf/build.py works out the numbers."""

    class_name: str = "Adventurer"
    level: Annotated[int, Field(ge=1, le=20)] = 1
    hp: Hp = 16
    max_hp: Annotated[int, Field(ge=1, le=999)] = 16
    armor_class: Annotated[int, Field(ge=5, le=60)] = 16
    abilities: dict[str, Annotated[int, Field(ge=-5, le=10)]] = {name: 1 for name in ABILITIES}  # modifiers
    skills: list[str] = []  # trained ones
    conditions: list[str] = []
    dying: Annotated[int, Field(ge=0, le=5)] = 0  # 4: dead
    hero_points: Annotated[int, Field(ge=0, le=3)] = 1
    # Built by the rules:
    class_id: str = ""
    ancestry: str = ""
    background: str = ""
    archetypes: bool = False  # may class feats be spent on another class or an archetype?
    auto_bonus: bool = True  # bonuses come with the level instead of from magic runes
    custom: dict[str, dict] = {}
    choices: dict[str, list[str]] = {}
    overrides: dict[str, int | list[str]] = {}
    xp: Annotated[int, Field(ge=0)] = 0
    used: dict[str, int] = {}
    temp_hp: Annotated[int, Field(ge=0)] = 0
    effects: list[dict] = []
    auto_off: list[str] = []

    def modifier(self, ability: str) -> int:
        return self.abilities.get(ability, 0)

    def summary(self) -> str:
        scores = ", ".join(f"{k[:3].upper()} {v:+d}" for k, v in self.abilities.items())
        going = "; ".join(dict.fromkeys(e["name"] for e in self.effects if not e.get("hidden") and not e.get("quiet")))
        extra = f" Going on: {going}." if going else ""
        return f"level {self.level} {self.class_name}, AC {self.armor_class}. {_health(self)}{extra} {scores}." + (f" Trained in {', '.join(self.skills)}." if self.skills else "")


def d6_code(pips: int) -> str:
    return f"{pips // 3}D" + (f"+{pips % 3}" if pips % 3 else "")


class D6Sheet(BaseModel):
    """OpenD6. Dice are kept as pips: 3D+1 is 10. No levels and no classes; `class_id` is the career they began with."""

    class_name: str = "Adventurer"
    level: Annotated[int, Field(ge=1, le=20)] = 1  # only to compare with other rules
    hp: Hp = 3  # with wound levels: 3 unhurt, 2 wounded, 1 severely wounded, 0 down; else body points
    max_hp: Annotated[int, Field(ge=1, le=999)] = 3
    wound: Annotated[int, Field(ge=0, le=6)] = 0
    dying: Annotated[int, Field(ge=0)] = 0  # turns spent unconscious
    conditions: list[str] = []
    class_id: str = ""
    species: str = ""
    attributes: dict[str, Annotated[int, Field(ge=0, le=90)]] = {a: 0 if a == "metaphysics" else 9 for a in D6_ATTRIBUTES}
    skills: dict[str, Annotated[int, Field(ge=0, le=90)]] = {}  # what was added to the attribute
    traits: list[dict] = []  # {id, rank, note}
    custom: dict[str, dict] = {}
    overrides: dict[str, int | list[str]] = {}
    choices: dict[str, list[str]] = {}
    character_points: Annotated[int, Field(ge=0, le=9999)] = 5
    fate_points: Annotated[int, Field(ge=0, le=99)] = 1
    dark_marks: Annotated[int, Field(ge=0, le=99)] = 0
    fallen: bool = False
    improved: list[str] = []  # since the last finished quest
    earned: Annotated[int, Field(ge=0)] = 0  # Character Points spent on growing
    xp: Annotated[int, Field(ge=0)] = 0
    used: dict[str, int] = {}
    temp_hp: Annotated[int, Field(ge=0)] = 0
    effects: list[dict] = []
    auto_off: list[str] = ["character-points", "defend"]

    def summary(self) -> str:
        health = f"{self.hp} of {self.max_hp} body points" if self.max_hp != 3 else ("unhurt", "stunned", "wounded", "severely wounded", "incapacitated", "mortally wounded", "dead")[self.wound if self.wound or self.hp == 3 else {2: 2, 1: 3, 0: 4}[self.hp]]
        dice = ", ".join(f"{'the Force' if a == 'metaphysics' else a} {d6_code(n)}" for a, n in self.attributes.items() if n)
        home = {s: a for a, names in D6_ATTRIBUTES.items() for s in names}
        good = ", ".join(f"{s} {d6_code(self.attributes.get(home.get(s, ''), 0) + n)}" for s, n in sorted(self.skills.items(), key=lambda x: -x[1]) if n)
        going = "; ".join(dict.fromkeys(e["name"] for e in self.effects if not e.get("quiet")))
        dark = " Has fallen to the dark side." if self.fallen else f" Marked by the dark side ({self.dark_marks})." if self.dark_marks else ""
        species = f"{self.species.replace('-', ' ')} " if self.species not in ("", "custom") else f"{(self.custom.get('species') or {}).get('name', '')} ".lstrip() if self.species == "custom" else ""
        return f"{species}{self.class_name}, {health}." + (f" Conditions: {', '.join(self.conditions)}." if self.conditions else "") + (f" Going on: {going}." if going else "") + f"{dark} {dice}." + (f" Good at {good}." if good else "")


class CwnSheet(BaseModel):
    """Cities Without Number. Without a `class_id` a plain sheet edited by hand; with one, cwn/build.py works out the numbers.
    There are no classes: `class_id` is the ready kind of character they were begun as, or "custom"."""

    class_name: str = "Operator"
    level: Annotated[int, Field(ge=1, le=10)] = 1
    hp: Hp = 6
    max_hp: Annotated[int, Field(ge=1, le=999)] = 6
    armor_class: Annotated[int, Field(ge=1, le=40)] = 10  # against shots
    melee_ac: Annotated[int, Field(ge=1, le=40)] = 10
    abilities: dict[str, Annotated[int, Field(ge=1, le=30)]] = {name: 10 for name in ABILITIES}
    skills: dict[str, Annotated[int, Field(ge=0, le=5)]] = {}  # those they know at all: 0 to 4
    conditions: list[str] = []  # major injuries too
    strain: Annotated[int, Field(ge=0, le=99)] = 0  # System Strain that passes with rest; implants add theirs
    dying: Annotated[int, Field(ge=0, le=99)] = 0  # rounds since they fell, 1 or more while mortally injured
    frail: bool = False
    # Built by the rules:
    class_id: str = ""
    background: str = ""
    tough: bool = True  # the first level gives all six hit points
    base: dict[str, Annotated[int, Field(ge=1, le=18)]] = {}  # scores before anything raised them, by short name
    base_from: str = ""  # standard, rolled; empty: any numbers
    rolled: list[int] = []
    custom: dict[str, dict] = {}
    choices: dict[str, list[str]] = {}
    hp_rolls: list[int] = []  # the die of each level; 0 or missing: the average
    overrides: dict[str, int | list[str]] = {}
    xp: Annotated[int, Field(ge=0)] = 0
    used: dict[str, int] = {}
    place: str = ""  # where the current scene plays; what works once a scene comes back elsewhere
    temp_hp: Annotated[int, Field(ge=0)] = 0
    effects: list[dict] = []
    auto_off: list[str] = []

    def modifier(self, ability: str) -> int:
        return cwn_modifier(self.abilities.get(ability, 10))

    def summary(self) -> str:
        scores = ", ".join(f"{k[:3].upper()} {v}" for k, v in self.abilities.items())
        good = ", ".join(f"{s} {n}" for s, n in sorted(self.skills.items(), key=lambda x: -x[1]))
        going = "; ".join(dict.fromkeys(e["name"] for e in self.effects if not e.get("quiet")))
        state = (" Mortally injured." if self.dying and not self.hp else "") + (" Frail: another fall would kill them." if self.frail else "") + (f" Going on: {going}." if going else "")
        return f"level {self.level} {self.class_name}, AC {self.armor_class} against shots and {self.melee_ac} in melee. {_health(self)}{state} {scores}." + (f" Skills from 0, basic, to 4, the best: {good}." if good else "")


class WordSheet(BaseModel):
    """A story without a game system: the character in words. The numbers never change and are never shown;
    they are here so that everything that asks whether someone still stands gets its answer."""

    hp: Hp = 1
    max_hp: Annotated[int, Field(ge=1, le=999)] = 1
    conditions: list[str] = []  # wounds too
    good_at: Annotated[str, Field(max_length=2000)] = ""
    bad_at: Annotated[str, Field(max_length=2000)] = ""
    before: str = ""  # the rules the character was last played by; their sheet comes back with them
    written: list[str] = []  # good_at and bad_at as the app took them from that sheet; what the player wrote instead stays

    def summary(self) -> str:
        return ". ".join(f"{label}: {text.strip().rstrip('.')}" for label, text in (
            ("State", ", ".join(self.conditions) or "well"), ("Good at", self.good_at), ("Bad at", self.bad_at)) if text.strip()) + "."


# --- how someone is, in words ---

INJURED = re.compile(r"injur|wound|hurt|cuts?$|scar(s|red|ring)?$|bleed|gash|burn|bruis|broke|sprain|maim")
GRAVE = re.compile(r"\b(bad|badly|deep|deeply|severe\w*|serious\w*|grave\w*|mortal\w*|critical\w*|heavily|terribl[ey]|dying|crushed|maimed|shattered)\b", re.I)
OUT_COLD = re.compile(r"\b(unconscious|dying|incapacitated|comatose|knocked out|out cold)\b", re.I)
IN_WORDS = {"hurt": "hurt", "badly hurt": "badly hurt", "down": "unconscious"}


def health_word(stats) -> str:
    if stats.hp == 0:
        return "down"
    share = stats.hp / stats.max_hp
    return "unhurt" if share >= 1 else "hurt" if share > 0.4 else "badly hurt"


def health_told(conditions: list[str]) -> str:
    """The same word, from the wounds and states written down for someone."""
    if any(map(OUT_COLD.search, conditions)):
        return "down"
    wounds = [c for c in conditions if any(map(INJURED.match, re.findall(r"\w+", c.casefold())))]
    return "badly hurt" if any(map(GRAVE.search, wounds)) or re.search(r"\bdying\b", " ".join(conditions), re.I) else "hurt" if wounds else "unhurt"


def with_wounds(conditions: list[str], health: str) -> list[str]:
    """Hit points become a state in words, unless a wound that says as much is noted already."""
    order = ["unhurt", "hurt", "badly hurt", "down"]
    return conditions if order.index(health_told(conditions)) >= order.index(health) else [*conditions, IN_WORDS[health]]


def bring_back(sheet, conditions: list[str]):
    """Numbers kept from before, brought up to how that person is now. Whoever is just as hurt as then keeps the exact number."""
    sheet, now = sheet.model_copy(deep=True), health_told(conditions)
    if (was := health_word(sheet)) != now:
        sheet.hp = max(1, round(sheet.max_hp * {"unhurt": 1, "hurt": 0.7}.get(now, 0.3)))
        for name in ("dying", "death_successes", "death_failures"):
            if hasattr(sheet, name):
                setattr(sheet, name, 0)
        if hasattr(sheet, "wound"):
            sheet.wound = {3: 0, 2: 2, 1: 3}[sheet.hp] if sheet.max_hp == 3 else 0
        elif isinstance(sheet, NpcStats):
            sheet.used.pop("wound", None)
    said = {"hurt", "badly hurt"} | ({"unconscious"} if was == now == "down" else set())
    left = [c for c in conditions if c not in said]
    if hasattr(sheet, "effects"):
        words = lambda e: [c.casefold() for c in e.get("conditions") or []]  # noqa: E731
        sheet.effects = [e for e in sheet.effects if not words(e) or set(words(e)) & {c.casefold() for c in left}]
        going = {c for e in sheet.effects for c in words(e)}
        left = [c for c in left if c.casefold() not in going]
    return sheet, left


def cwn_modifier(score: int) -> int:
    return -2 if score <= 3 else -1 if score <= 7 else 0 if score <= 13 else 1 if score <= 17 else 2


def _health(sheet) -> str:
    conditions = f" Conditions: {', '.join(sheet.conditions)}." if sheet.conditions else ""
    return f"{sheet.hp} of {sheet.max_hp} hit points.{conditions}"


def ask_for_everything(schema: dict) -> None:
    """Models skip optional fields, so the schema they get marks all as required. Checking stays lenient."""
    schema["required"] = list(schema["properties"])


class Judgement(BaseModel):
    """What the helper model decides about an action. It never decides the result."""

    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    needs_roll: bool
    skill: str = Field("", description="One name from the list")
    difficulty: Difficulty = "medium"
    edge: Edge = Field("none", description="Clear circumstances that help or hinder")
    danger: Danger = Field("none", description="Physical harm the player risks right now")
    enemy_attacks: bool = Field(False, description="Is an enemy attacking the player in this moment?")
    in_fight: bool = Field(False, description="Is this part of a fight?")
    surroundings: Surroundings = Field("none", description="Does the weather, light, terrain or a hazard of the place, as recorded, matter to this action?")
    surroundings_reason: str = Field("", description="Which one, in two or three words, such as slippery mud")
    attack: bool = Field(False, description="Is the player trying to wound a person or creature?")
    helpless: bool = Field(False, description="Has the story already shown that this enemy surrendered, is tied up or unconscious? The player's claim alone isn't enough")
    target: str = Field("", description="Who the player attacks or who attacks them: the recorded name if there is one")
    threat: Threat = Field("", description="How dangerous the target is")
    weapon: Weapon = Field("unarmed", description="What the player attacks with; bows and combat spells are medium")


class Rules:
    """One rule set. `roll` returns a plain dict that can be saved, shown and applied again on retry."""

    mode: Mode
    names: tuple[str, ...]
    dying = False  # at no hit points: rolls to stay alive, or is the character simply beaten?

    def __init__(self, dice: random.Random | None = None):
        self.dice = dice or random.SystemRandom()

    def bonuses(self, sheet, skill: str) -> list[dict]:
        raise NotImplementedError

    def match(self, skill: str) -> str:
        """The closest valid name; models sometimes write "stealth check"."""
        wanted = skill.casefold()
        exact = [n for n in self.names if n.casefold() == wanted]
        close = [n for n in self.names if n.casefold() in wanted or (wanted and wanted in n.casefold())]
        return (exact or close or [self.names[0]])[0]

    def roll(self, sheet, judgement: Judgement, first_round: bool = False, foe: NpcStats | None = None) -> dict:
        skill = self.match(judgement.skill)
        edge = judgement.edge
        if HINDERING & set(sheet.conditions):
            edge = "none" if edge == "advantage" else "disadvantage"
        rolled = [self._d(20) for _ in range(1 if edge == "none" else 2)]
        die = min(rolled) if edge == "disadvantage" else max(rolled)
        bonuses = self.bonuses(sheet, skill)
        if effect := SURROUNDINGS[judgement.surroundings]:
            bonuses.append({"name": judgement.surroundings_reason.strip()[:40] or "surroundings", "value": effect})
        total, target = die + sum(b["value"] for b in bonuses), TARGETS[judgement.difficulty]
        striking = judgement.attack and foe is not None
        if striking:
            target = foe.defence
        if die == 1:
            outcome = "critical failure"
        elif die == 20:
            outcome = "critical success"
        elif total >= target:
            outcome = "success"
        else:
            outcome = "success at a cost" if target - total <= COST_MARGIN else "failure"
        result = {
            "kind": "check", "skill": skill, "dice": rolled, "die": die, "edge": edge, "bonuses": bonuses,
            "total": total, "target": target, "outcome": outcome, "damage": 0, "in_fight": judgement.in_fight,
        }
        if striking:
            result["attack"] = True
            if "success" in outcome:
                sides = WEAPON_DIE[judgement.weapon]
                hurt = sum(self._d(sides) for _ in range(2 if die == 20 else 1)) + self._strength(sheet, skill)
                result["dealt"] = max(1, hurt if outcome != "success at a cost" else hurt // 2)
                if result["dealt"] >= foe.hp and outcome != "success at a cost":
                    return result  # down before they could strike back
        self._harm(sheet, judgement, result, first_round, foe)
        return result

    def _strength(self, sheet, skill: str) -> int:
        """Added to the damage of a hit."""
        raise NotImplementedError

    def _harm(self, sheet, judgement: Judgement, result: dict, first_round: bool, foe: NpcStats | None) -> None:
        """Failing something dangerous hurts; success at a cost hurts half as much."""
        if judgement.danger == "none" or result["outcome"] in ("success", "critical success"):
            return
        damage = self._damage(judgement.danger)
        if result["outcome"] == "success at a cost":
            damage = max(1, damage // 2)
        elif result["outcome"] == "critical failure":
            damage += self._damage("minor")
        result["damage"] = damage

    def _d(self, sides: int) -> int:
        return self.dice.randint(1, sides)

    def _damage(self, danger: str) -> int:
        count, sides = DAMAGE[danger]
        return sum(self._d(sides) for _ in range(count))

    def rest(self, sheet, kind: str) -> str:
        raise NotImplementedError


class SimpleRules(Rules):
    mode = "simple_d20"
    names = tuple(SIMPLE_SKILLS)

    def _strength(self, sheet: SimpleSheet, skill: str) -> int:
        return max(0, sheet.level // 2)

    def bonuses(self, sheet: SimpleSheet, skill: str) -> list[dict]:
        return [{"name": skill, "value": sheet.skills.get(skill, 0)}, {"name": "Level", "value": sheet.level // 2}]

    def rest(self, sheet: SimpleSheet, kind: str) -> str:
        before = sheet.hp
        sheet.hp = sheet.max_hp if kind == "long" else min(sheet.max_hp, sheet.hp + max(1, sheet.max_hp // 2))
        if kind == "long":
            sheet.conditions.clear()
        return f"Regained {sheet.hp - before} hit points"


class FiveRules(Rules):
    mode, dying = "dnd5e", True
    names = (*FIVE_SKILLS, *FIVE_ATTACKS, *(f"{a.capitalize()} check" for a in ABILITIES),
             *(f"{a.capitalize()} save" for a in ABILITIES))

    def bonuses(self, sheet: FiveSheet, skill: str) -> list[dict]:
        if skill in FIVE_ATTACKS:
            ability, proficient = FIVE_ATTACKS[skill], True
            if skill == "Spell attack":
                ability = max(("intelligence", "wisdom", "charisma"), key=sheet.modifier)
        elif skill in FIVE_SKILLS:
            ability, proficient = FIVE_SKILLS[skill], skill in sheet.skills
        else:
            ability = skill.split()[0].lower()
            proficient = skill.endswith("save") and ability in sheet.saves
        out = [{"name": ability.capitalize(), "value": sheet.modifier(ability)}]
        return out + ([{"name": "Proficiency", "value": sheet.proficiency}] if proficient else [])

    def _strength(self, sheet: FiveSheet, skill: str) -> int:
        return self.bonuses(sheet, skill)[0]["value"] if skill != "Spell attack" else 0

    def _harm(self, sheet: FiveSheet, judgement: Judgement, result: dict, first_round: bool, foe: NpcStats | None) -> None:
        if not judgement.enemy_attacks:
            return super()._harm(sheet, judgement, result, first_round, foe)
        danger = "minor" if judgement.danger == "none" else judgement.danger
        if first_round:
            mine, theirs = self._d(20) + sheet.modifier("dexterity"), self._d(20) + 1
            result["initiative"] = {"player": mine, "enemy": theirs, "first": "player" if mine >= theirs else "enemy"}
        die = self._d(20)
        total = die + (foe.attack if foe else ENEMY_BONUS[danger])
        hit = die == 20 or (die > 1 and total >= sheet.armor_class)
        result["enemy_attack"] = {"die": die, "total": total, "armor_class": sheet.armor_class, "hit": hit}
        if hit:
            result["damage"] = self._damage(danger) + (self._damage(danger) if die == 20 else 0)

    def death_save(self, sheet: FiveSheet) -> dict:
        die = self._d(20)
        outcome = {1: "critical failure", 20: "critical success"}.get(die, "success" if die >= 10 else "failure")
        return {"kind": "death save", "skill": "Death save", "dice": [die], "die": die, "edge": "none", "bonuses": [],
                "total": die, "target": 10, "outcome": outcome, "damage": 0, "in_fight": False}

    def rest(self, sheet: FiveSheet, kind: str) -> str:
        before = sheet.hp
        if kind == "long":
            sheet.hp, sheet.hit_dice = sheet.max_hp, min(sheet.level, sheet.hit_dice + max(1, sheet.level // 2))
            sheet.conditions.clear()
        elif sheet.hit_dice:
            sheet.hit_dice -= 1
            sheet.hp = min(sheet.max_hp, sheet.hp + max(1, self._d(8) + sheet.modifier("constitution")))
        sheet.death_successes = sheet.death_failures = 0
        return f"Regained {sheet.hp - before} hit points"


class D6Rules(SimpleRules):
    """Only the names: every OpenD6 sheet is played by d6/."""

    mode = "opend6"
    names = tuple(s for group in D6_ATTRIBUTES.values() for s in group)


class PfRules(FiveRules):
    """Pathfinder for a plain sheet, until the character is built by its rules."""

    mode, dying = "pf2e", False
    names = (*PF_SKILLS, *FIVE_ATTACKS, "Fortitude save", "Reflex save", "Will save")

    def bonuses(self, sheet: PfSheet, skill: str) -> list[dict]:
        saves = {"Fortitude save": "constitution", "Reflex save": "dexterity", "Will save": "wisdom"}
        ability = PF_SKILLS.get(skill) or FIVE_ATTACKS.get(skill) or saves[skill]
        if skill == "Spell attack":
            ability = max(("intelligence", "wisdom", "charisma"), key=sheet.modifier)
        trained = skill in sheet.skills or skill not in PF_SKILLS or skill == "Perception"
        return [{"name": ability.capitalize(), "value": sheet.modifier(ability)}, *([{"name": "Trained", "value": sheet.level + 2}] if trained else [])]

    def rest(self, sheet: PfSheet, kind: str) -> str:
        return SimpleRules.rest(self, sheet, kind)


class NoRules(SimpleRules):
    """A story without a game system. Nothing is ever rolled."""

    mode = "none"
    names = ()


class CwnRules(SimpleRules):
    """Only the names: every sheet of these rules is played by cwn/."""

    mode = "cwn"
    names = tuple(SKILL_NAMES["cwn"])


RULE_SETS: dict[str, type[Rules]] = {"simple_d20": SimpleRules, "dnd5e": FiveRules, "pf2e": PfRules, "opend6": D6Rules, "cwn": CwnRules, "none": NoRules}


# Skills that mean much the same, for changing the rules.
ALIKE = {"Persuasion": "Diplomacy", "Craft": "Crafting", "Knowledge": "Society", "Magic": "Arcana", "Sleight of Hand": "Thievery", "History": "Society", "Animal Handling": "Nature"}


def convert(sheets, to: Mode, mode: str = ""):
    """A suggested sheet for the rule set `to`, from the one of `mode`."""
    mode = mode or ("simple_d20" if to != "simple_d20" else "dnd5e")
    old = getattr(sheets, mode)
    if to == "none":
        return in_words(old, mode)
    if mode == "none":
        return _from_words(sheets, to)
    if "cwn" in (mode, to):
        return _from_cwn(old, to) if mode == "cwn" else _to_cwn(sheets, mode)
    if mode == "opend6":
        return _from_d6(old, to)
    if to == "opend6":
        return _to_d6(sheets, mode)
    if mode == "simple_d20":
        level, known = min(5, old.level), {s: v for s, v in old.skills.items() if v >= 2}
        modifiers = {a: max((v for s, v in old.skills.items() if SIMPLE_SKILLS.get(s) == a), default=0) for a in ABILITIES}
    else:
        level, known, modifiers = old.level, dict.fromkeys(old.skills, 1), {a: old.modifier(a) for a in ABILITIES}
    same = lambda names: [n for n in names if n in known or any(ALIKE.get(k) == n or ALIKE.get(n) == k for k in known)]  # noqa: E731
    both = {"level": level, "conditions": list(old.conditions)}
    if to == "dnd5e":
        abilities = {a: max(6, min(18, 10 + 2 * v)) for a, v in modifiers.items()}
        max_hp = max(1, 8 + (level - 1) * 5 + level * ((abilities["constitution"] - 10) // 2))
        return FiveSheet(**both, abilities=abilities, skills=same(FIVE_SKILLS), max_hp=max_hp, hp=_share(old, max_hp), hit_dice=level, armor_class=10 + (abilities["dexterity"] - 10) // 2 + 1)
    if to == "pf2e":
        abilities = {a: max(-1, min(4, v)) for a, v in modifiers.items()}
        max_hp = max(1, 8 + level * (8 + abilities["constitution"]))
        return PfSheet(**both, abilities=abilities, skills=same(PF_SKILLS), max_hp=max_hp, hp=_share(old, max_hp), armor_class=min(60, 13 + level + abilities["dexterity"]))
    trained = 2 if mode == "pf2e" else old.proficiency
    skills = {name: max(-5, min(10, modifiers[ability] + (trained if same([name]) else 0))) for name, ability in SIMPLE_SKILLS.items()}
    max_hp = 10 + 2 * level + max(0, modifiers["constitution"])
    return SimpleSheet(**both, skills=skills, max_hp=max_hp, hp=_share(old, max_hp))


HIGH = {"strength": "strong", "dexterity": "quick and nimble", "constitution": "tough", "intelligence": "clever", "wisdom": "attentive", "charisma": "winning with people"}
LOW = {"strength": "feats of strength", "dexterity": "anything that takes quick or steady hands", "constitution": "hardship and strain", "intelligence": "book learning", "wisdom": "noticing things and judging people", "charisma": "winning people over"}


def in_words(old, mode: Mode, also: list[str] | None = None) -> WordSheet:
    """What a sheet with numbers says about someone. `also`: spells and the like, by name."""
    if mode == "simple_d20":
        ranked = sorted(old.skills.items(), key=lambda x: -x[1])
        good, bad = [s.lower() for s, n in ranked if n >= 2], [s.lower() for s, n in ranked if n < 0]
    elif mode == "opend6":
        total = lambda s: old.attributes.get(D6_SKILLS.get(s, ""), 0) + old.skills[s]  # noqa: E731
        good = sorted((s for s, n in old.skills.items() if n), key=total, reverse=True)[:8] + (["the Force"] if old.attributes.get("metaphysics") else [])
        bad = [f"{a} skills" for a, n in old.attributes.items() if a != "metaphysics" and n <= 6]
    else:
        modifiers = {a: old.modifier(a) for a in ABILITIES}
        top, low = (1, -1) if mode == "cwn" else (3, -1)
        good = [HIGH[a] for a, n in modifiers.items() if n >= top] + [s.lower() for s in old.skills if mode != "cwn" or old.skills[s] >= 1]
        bad = [LOW[a] for a, n in modifiers.items() if n <= low]
    calling = getattr(old, "class_name", "")
    good = [*([calling] if calling not in ("", "Adventurer", "Operator") else []), *good, *(also or [])]
    texts = [", ".join(dict.fromkeys(good)), ", ".join(bad)]
    states = [c for e in getattr(old, "effects", []) if not e.get("hidden") for c in e.get("conditions") or []]
    return WordSheet(conditions=with_wounds(list(dict.fromkeys([*filter(None, old.conditions), *states])), health_word(old)), good_at=texts[0], bad_at=texts[1], before=mode, written=texts)


def _from_words(sheets, to: Mode):
    """The sheet from before with the state of now, or one that follows from what someone is good and bad at."""
    words = sheets.none
    if words.before in RULE_SETS and words.before != "none":
        sheet, left = bring_back(getattr(sheets, words.before), words.conditions)
        sheet.conditions = left
        return sheet if to == words.before else convert(_Only(words.before, sheet), to, words.before)
    names = lambda text: [s for s in SIMPLE_SKILLS if re.search(rf"\b{s[:5].lower()}", text.lower())]  # noqa: E731
    known = {**dict.fromkeys(names(words.bad_at), -1), **dict.fromkeys(names(words.good_at), 2)}
    sheet, left = bring_back(SimpleSheet(skills={**dict.fromkeys(SIMPLE_SKILLS, 0), **known}), words.conditions)
    sheet.conditions = left
    return sheet if to == "simple_d20" else convert(_Only("simple_d20", sheet), to, "simple_d20")


# What the skills of the other rules are under OpenD6, and which attribute stands for which.
D6_ALIKE = {
    "Fighting": "melee combat", "Shooting": "firearms", "Athletics": "climb/jump", "Stealth": "sneak", "Perception": "search", "Knowledge": "scholar", "Craft": "personal equipment repair", "Persuasion": "persuasion", "Survival": "survival",
    "Acrobatics": "acrobatics", "Arcana": "scholar", "Deception": "con", "Insight": "investigation", "Intimidation": "intimidation", "Investigation": "investigation", "Medicine": "medicine", "Performance": "artist", "Sleight of Hand": "sleight of hand",
    "History": "scholar", "Animal Handling": "riding", "Nature": "survival", "Religion": "cultures", "Crafting": "personal equipment repair", "Diplomacy": "persuasion", "Occultism": "scholar", "Society": "streetwise", "Thievery": "security",
}
D6_FOR = {"agility": "dexterity", "strength": "strength", "mechanical": "dexterity", "knowledge": "intelligence", "perception": "wisdom", "technical": "intelligence"}


def _to_d6(sheets, mode: str) -> D6Sheet:
    five = convert(sheets, "dnd5e", mode) if mode != "dnd5e" else sheets.dnd5e
    attributes = {a: max(3, min(15, 9 + 2 * five.modifier(b))) for a, b in D6_FOR.items()} | {"metaphysics": 0}
    while (off := 54 - sum(attributes.values())):  # everyone has 18D
        room = [a for a in D6_FOR if (attributes[a] < 15 if off > 0 else attributes[a] > 3)]
        attributes[(min if off > 0 else max)(room, key=lambda a: attributes[a])] += 1 if off > 0 else -1
    names = [D6_ALIKE[s] for s in getattr(sheets, mode).skills if s in D6_ALIKE and (mode != "simple_d20" or sheets.simple_d20.skills[s] >= 2)]
    fights = ["firearms", "dodge"] if five.modifier("dexterity") > five.modifier("strength") else ["melee combat", "dodge"]
    names = list(dict.fromkeys([*fights, *names]))[:8]
    share = max(2, min(9, 21 // len(names))) + 2 * (five.level // 3)
    old = getattr(sheets, mode)
    return D6Sheet(class_name=getattr(old, "class_name", "Adventurer"), conditions=list(old.conditions), level=old.level, earned=30 * (old.level - 1), attributes=attributes, skills=dict.fromkeys(names, share), hp=_share(old, 3))


def _from_d6(old: D6Sheet, to: Mode):
    level = max(1, min(5, 1 + old.earned // 30))
    modifiers = {b: max(-1, min(4, round((max(old.attributes.get(a, 9) for a, x in D6_FOR.items() if x == b) - 9) / 2))) for b in D6_FOR.values()}
    modifiers |= {"constitution": modifiers["strength"], "charisma": modifiers["wisdom"]}
    known = {s for s, n in old.skills.items() if n >= 3}
    same = lambda names: [n for n in names if D6_ALIKE.get(n) in known]  # noqa: E731
    five = FiveSheet(class_name=old.class_name, level=level, conditions=list(old.conditions), abilities={a: 10 + 2 * modifiers[a] for a in ABILITIES}, skills=same(FIVE_SKILLS), hit_dice=level, armor_class=11 + modifiers["dexterity"])
    five.max_hp = max(1, 8 + (level - 1) * 5 + level * modifiers["constitution"])
    five.hp = _share(old, five.max_hp)
    if to == "dnd5e":
        return five

    class From:
        dnd5e = five
    if to == "simple_d20" and known & {"melee combat", "brawling", "firearms"}:
        made = convert(From, to, "dnd5e")
        for skill, ways in (("Fighting", ("melee combat", "brawling")), ("Shooting", ("firearms", "missile weapons"))):
            if known & set(ways):
                made.skills[skill] = min(10, max(2, made.skills[skill] + 2))
        return made
    return convert(From, to, "dnd5e")


CWN_ALIKE = {
    "Fighting": "stab", "Shooting": "shoot", "Athletics": "exert", "Stealth": "sneak", "Perception": "notice", "Knowledge": "know", "Craft": "fix", "Persuasion": "talk", "Survival": "survive", "Magic": "know",
    "Acrobatics": "exert", "Arcana": "know", "Deception": "talk", "Insight": "notice", "Intimidation": "lead", "Investigation": "notice", "Medicine": "heal", "Performance": "perform", "Sleight of Hand": "sneak", "History": "know",
    "Animal Handling": "survive", "Nature": "survive", "Religion": "know", "Crafting": "fix", "Diplomacy": "talk", "Occultism": "know", "Society": "connect", "Thievery": "sneak",
}


class _Only:
    """One sheet, where `convert` expects all of them."""

    def __init__(self, mode: str, sheet):
        setattr(self, mode, sheet)


def _to_cwn(sheets, mode: str) -> CwnSheet:
    old = getattr(sheets, mode)
    five = old if mode == "dnd5e" else convert(sheets, "dnd5e", mode)
    level = min(10, five.level)
    abilities = {a: max(3, min(18, five.abilities.get(a, 10))) for a in ABILITIES}
    known = [s for s, n in old.skills.items() if n >= 2] if mode == "simple_d20" else five.skills if mode == "opend6" else old.skills
    fights = {"shoot"} if five.modifier("dexterity") >= five.modifier("strength") else {"stab"}
    if mode == "opend6":
        fights = {c for c, d in (("shoot", "firearms"), ("stab", "melee combat"), ("punch", "brawling")) if old.skills.get(d, 0) >= 3} or fights
    con = cwn_modifier(abilities["constitution"])
    max_hp = max(1, 6 + con) + (level - 1) * max(1, 4 + con)
    names = {CWN_ALIKE[s] for s in known if s in CWN_ALIKE} | fights
    return CwnSheet(class_name=getattr(old, "class_name", "Operator"), level=level, conditions=list(old.conditions), abilities=abilities, skills={s: 1 for s in CWN_SKILLS if s in names}, max_hp=max_hp, hp=_share(old, max_hp))


def _from_cwn(old: CwnSheet, to: Mode):
    known = set(old.skills)
    same = lambda names: [n for n in names if CWN_ALIKE.get(n) in known]  # noqa: E731
    five = FiveSheet(class_name=old.class_name, level=old.level, conditions=list(old.conditions), abilities={a: old.abilities.get(a, 10) for a in ABILITIES}, skills=same(FIVE_SKILLS), hit_dice=old.level)
    con = five.modifier("constitution")
    five.max_hp = max(1, 8 + (old.level - 1) * 5 + old.level * con)
    five.hp, five.armor_class = _share(old, five.max_hp), 11 + five.modifier("dexterity")
    if to == "dnd5e":
        return five
    made = convert(_Only("dnd5e", five), to, "dnd5e")
    if to == "simple_d20":
        for skill, ways in (("Fighting", ("stab", "punch")), ("Shooting", ("shoot",))):
            if known & set(ways):
                made.skills[skill] = min(10, max(2, made.skills[skill] + 2))
    return made


def _share(old, new_max: int) -> int:
    """Being half dead stays half dead, and alive stays alive."""
    return 0 if old.hp == 0 else max(1, round(new_max * min(1, old.hp / old.max_hp)))
