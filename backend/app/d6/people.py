"""Those who take part: their dice, weapons, armor and wounds. Numbers are pips (see dice.py)."""
import re
from dataclasses import dataclass, field, replace

from ..blows import called
from .dice import CODE, code, pips
from .pack import Pack, bare

ATTRIBUTES = ("agility", "strength", "mechanical", "knowledge", "perception", "technical", "metaphysics")
WOUNDS = ("unhurt", "stunned", "wounded", "severely wounded", "incapacitated", "mortally wounded", "dead")
WHOLE = 3  # hit points under wound levels: 3 unhurt, 2 wounded, 1 severely wounded, 0 down. The rest of the app counts in these
CONDITIONS = ("stun", "wound", "incapacitated", "prone", "aiming", "dodging", "unconscious", "dazed")
# attributes, best skill, damage and armor of someone nobody has described, by threat
USUAL = {"": (6, 8, 9, 0), "ordinary": (6, 8, 9, 0), "trained": (7, 11, 11, 1), "dangerous": (9, 15, 13, 3), "monstrous": (12, 20, 17, 6)}


@dataclass
class Weapon:
    key: str
    name: str
    skill: str
    damage: int
    strength: bool = False  # the strength of whoever wields it counts too
    stun: bool = False
    ion: bool = False
    wide: int = 0  # damage to those standing near the target; 0: only the target
    item: str = ""  # key of the inventory item
    eaten: bool = False  # gone once it is used
    traits: list[str] = field(default_factory=list)

    @property
    def ranged(self) -> bool:
        return self.skill not in ("melee combat", "brawling")

    @property
    def energy(self) -> bool:
        return "energy blade" in self.traits


def read_damage(text: str) -> list[dict]:
    """ "Strength Damage +2D+2, or 5D stun" are two ways to hit."""
    out = []
    for part in re.split(r",? or ", text):
        if m := CODE.search(part):
            out.append({"damage": pips(m[0]), "strength": part.strip().casefold().startswith("strength"), "stun": "stun" in part, "ion": "ion" in part.split()})
    return out


def weapons_from(pack: Pack, key: str, name: str, rules: dict) -> list[Weapon]:
    skill = rules.get("skill", "")
    if not rules.get("damage") or skill not in pack.skills:
        return []
    ways = read_damage(rules["damage"])
    near = pips(rules["damage"].split(",")[1]) if "within" in rules["damage"] and "," in rules["damage"] else ways[0]["damage"] if "within" in rules["damage"] else 0
    eaten = skill == "throwing" and "within" in rules["damage"]
    traits = ["energy blade"] if "Deflecting" in rules.get("special", "") else []
    return [Weapon(f"{key}{'/stun' if i else ''}", f"{name}{' (stun)' if i and w['stun'] else ''}", skill, w["damage"], w["strength"], w["stun"], w["ion"], near, key, eaten, traits) for i, w in enumerate(ways)]


def item_rules(pack: Pack, item, atlas=None) -> dict:
    """What the rules know about something carried: its own card in the world, or the rules pack."""
    if item.ref in pack.items:
        return pack.items[item.ref]
    if atlas and (id_ := atlas.find("item", item.name)):
        if own := (atlas.data(id_).get("rules") or {}).get("opend6"):
            return own
    found = pack.find_item(item.name)
    return pack.items[found] if found else {}


def traits_of(pack: Pack, sheet) -> list[tuple[str, int, str]]:
    """(name, rank, what it is about) of everything special about the character: from the species, and chosen."""
    out = []
    own = pack.species.get(sheet.species) or sheet.custom.get("species") or {}
    for text in own.get("abilities", []):
        m = re.match(r"(.+?)(?:: (.+?))? \(R(\d+)[^)]*\)(.*)$", text)
        out.append((m[1], int(m[3]), (m[2] or "") + m[4]) if m else (text, 0, ""))
    for t in sheet.traits:
        if (o := pack.options.get(t["id"])) and o["kind"] == "ability":
            out.append((o["name"], t.get("rank", 1), t.get("note", "")))
    return out


class Body:
    is_hero = False
    side = "party"
    threat = ""
    person = None

    def __init__(self, id_: str, name: str, pack: Pack):
        self.id, self.name, self.pack = id_, name, pack
        self.attributes: dict[str, int] = {}
        self.totals: dict[str, int] = {}  # skills with dice of their own, complete
        self.scale = 0
        self.fate = False  # a Fate Point doubles their own dice this round
        self.actions = 1
        self.defending: int | None = None  # the roll that replaces 10
        self.guard_with = "dodges"
        self.cover = 0

    # hit points
    hp = property(lambda self: self.home.hp, lambda self, v: setattr(self.home, "hp", v))
    max_hp = property(lambda self: self.home.max_hp, lambda self, v: setattr(self.home, "max_hp", v))
    effects = property(lambda self: self.home.effects)

    @property
    def up(self) -> bool:
        return self.hp > 0

    def has(self, what: str):
        """The effect of this name, if it lasts."""
        return next((e for e in self.effects if e["id"] == what), None)

    def summed(self, what: str) -> int:
        return sum(e.get(what, 0) for e in self.effects)

    def attribute(self, name: str) -> int:
        return self.attributes.get(name, 0) + sum(e["attribute"].get(name, 0) for e in self.effects if e.get("attribute"))

    def total(self, skill: str) -> int:
        """All dice of a skill or attribute, before wounds and other actions take some."""
        if skill in ATTRIBUTES:
            return self.attribute(skill)
        home = self.pack.skills[skill]["attribute"]
        raised = self.attribute(home) - self.attributes.get(home, 0)
        value = self.totals.get(skill, self.attributes.get(home, 0)) + raised
        lent = max((e["skill"].get(skill, 0) for e in self.effects if e.get("skill")), default=0)
        return max(value, lent)

    def bonuses(self, skill: str) -> list[dict]:
        out = [{"name": e["name"], "value": e["bonus"][skill]} for e in self.effects if e.get("bonus", {}).get(skill)]
        return out

    @property
    def wound(self) -> int:
        """0 to 6, see WOUNDS. What the hit points say wins over what was noted, as they can be changed by hand."""
        if self.body_points:
            return 0 if self.hp else max(4, self.noted)
        fits = {WHOLE: (0,), 2: (2,), 1: (3, 4), 0: (4, 5, 6)}[min(WHOLE, self.hp)]
        return self.noted if self.noted in fits else fits[0]

    body_points = False
    noted = 0
    mook = False

    @property
    def hindered(self) -> int:
        """Dice taken from everything they do."""
        pain = 0 if self.has("ease-pain") else {2: 1, 3: 2, 4: 3}.get(self.wound, 0)
        return pain + bool(self.has("stunned"))

    @property
    def strength_damage(self) -> int:
        return (max(self.total("strength"), self.total("lift")) // 3 + 1) // 2 * 3

    def shown(self, w: Weapon) -> str:
        return code(w.damage + (self.strength_damage if w.strength else 0)) + (" stun" if w.stun else " ion" if w.ion else "")

    @property
    def armor(self) -> int:
        return self.worn + self.summed("armor")

    worn = 0

    def best(self) -> Weapon | None:
        """What they do most harm with, hits included."""
        ways = [w for w in self.weapons().values() if not w.stun and not w.eaten and not w.ion]
        return max(ways, key=lambda w: self.total(w.skill) + (w.damage + (self.strength_damage if w.strength else 0)) * 0.8, default=None)


class Hero(Body):
    is_hero = True

    def __init__(self, name: str, sheet, items: dict, pack: Pack, atlas=None, body_points=False):
        super().__init__("player", name, pack)
        self.sheet = self.home = sheet
        self.items, self.atlas, self.body_points = items, atlas, body_points
        self.attributes = {a: sheet.attributes.get(a, 0) for a in ATTRIBUTES}
        self.traits = traits_of(pack, sheet)
        self.totals = {s: self.attributes[pack.skills[s]["attribute"]] + n for s, n in sheet.skills.items() if s in pack.skills and n > 0}
        self.trained = set(self.totals)
        self.resist = self.quick = self.healing = 0
        self.claws = 0
        self.natural: list[Weapon] = []
        for name_, rank, about in self.traits:
            low = about.casefold()
            if name_ == "Skill Bonus":
                for s in pack.skills:
                    if re.search(rf"(^|, ?| and ){re.escape(s)}($|,| and )", low):
                        self.totals[s] = self.total(s) + rank
                        self.trained.add(s)
            elif name_ == "Increased Attribute" and "while" not in low:
                for a in ATTRIBUTES:
                    if a in low:
                        self.attributes[a] += rank
                        self.totals = {s: n + rank * (pack.skills[s]["attribute"] == a) for s, n in self.totals.items()}
            elif name_ in ("Natural Armor", "Hardiness"):
                self.resist += rank * (3 if name_ == "Natural Armor" else 1)
            elif name_ == "Fast Reactions":
                self.quick += 3 * rank
            elif name_ == "Accelerated Healing":
                self.healing += 3 * rank
            elif name_ == "Natural Hand-to-Hand Weapon":
                self.claws += 3 * rank
            elif name_ == "Natural Ranged Weapon":
                self.natural.append(Weapon(f"natural-{len(self.natural)}", about.split(",")[0].capitalize() or "Natural weapon", "firearms", pips(about) or 9, stun="stun" in low))
            elif s := {"Iron Will": "willpower", "Water Breathing": "swim", "Sense of Direction": "navigation"}.get(name_):
                self.totals[s] = self.total(s) + 3 * rank
        self.wear()

    def wear(self) -> None:
        self.worn, self.armored = 0, []
        for item in self.items.values():
            rules = item_rules(self.pack, item, self.atlas)
            if item.equipped and (n := pips(rules.get("armor", 0))) and n > self.worn:
                self.worn, self.armored = n, [item.name]
                self.clumsy = {"-1D": 3, "-1": 1}.get((re.search(r"Agility (-1D?)", rules.get("special", "")) or [0, ""])[1], 0)
        if not self.worn:
            self.clumsy = 0

    noted = property(lambda self: self.sheet.wound, lambda self, v: setattr(self.sheet, "wound", v))

    def total(self, skill: str) -> int:
        value = super().total(skill)
        clumsy = getattr(self, "clumsy", 0)
        return value - clumsy if clumsy and (skill == "agility" or self.pack.skills.get(skill, {}).get("attribute") == "agility") else value

    def weapons(self) -> dict[str, Weapon]:
        out: list[Weapon] = []
        for key, item in self.items.items():
            rules = item_rules(self.pack, item, self.atlas)
            if item.equipped or rules.get("skill") == "throwing":
                out += weapons_from(self.pack, key, item.name, rules)
        out += [*self.natural, Weapon("fist", "Claws" if self.claws else "Fist", "brawling", self.claws, strength=True)]
        return {w.key: w for w in out}


class Npc(Body):
    def __init__(self, id_: str, name: str, stats, pack: Pack, threat="", person=None, side="foes", atlas=None, body_points=False):
        super().__init__(id_, name, pack)
        self.stats = self.home = stats
        self.threat, self.person, self.side, self.atlas, self.body_points = threat, person, side, atlas, body_points
        d = stats.dice
        base, best, self.usual_damage, armor = USUAL.get(threat, USUAL[""])
        known = d.get("attributes") or {}
        self.attributes = {a: pips(known[a]) if a in known else (0 if a == "metaphysics" else 3 if known else base) for a in ATTRIBUTES}
        self.totals = {s: pips(v) for s, v in (d.get("skills") or {}).items() if s in pack.skills}
        self.scale, self.worn = int(d.get("scale") or 0), pips(d["armor"]) if d.get("armor") else 0 if known else armor
        self.own_strength_damage = pips(d.get("strength_damage", 0))
        self.attack = None
        if m := re.match(r"(.+?) (\d+D(?:\+\d)?)$", str(d.get("attack") or "")):  # creatures: "brawling 3D"
            self.attack = m[1] if m[1] in pack.skills else "brawling"
            self.totals[self.attack] = max(self.totals.get(self.attack, 0), pips(m[2]))
        self.trained = set(self.totals)
        if not self.totals and not known:
            for s in ("firearms", "melee combat", "brawling", "dodge"):
                self.totals[s] = best if s != "dodge" else best - 3
        whole = int(d.get("body_points") or 0) or {"trained": 28, "dangerous": 35, "monstrous": 45}.get(threat, 22)
        if body_points != (stats.max_hp != WHOLE):  # the way of counting was changed
            share, stats.max_hp = stats.hp / max(1, stats.max_hp), min(999, whole) if body_points else WHOLE
            stats.hp = max(1, round(share * stats.max_hp)) if share else 0

    noted = property(lambda self: self.stats.used.get("wound", 0), lambda self, v: self.stats.used.__setitem__("wound", v))
    resist = quick = 0

    @property
    def strength_damage(self) -> int:
        return self.own_strength_damage or super().strength_damage

    @property
    def armed(self) -> bool:
        """Do their own numbers or belongings say what they fight with?"""
        return bool(self.attack or self.person and any(weapons_from(self.pack, k, i.name, item_rules(self.pack, i, self.atlas)) for k, i in self.person.inventory.items()))

    @property
    def mook(self) -> bool:
        """Nameless ones go down at the first real wound."""
        return self.side == "foes" and self.person is None and self.threat in ("", "ordinary") and not self.stats.dice.get("attributes")

    def weapons(self) -> dict[str, Weapon]:
        d, out = self.stats.dice, []
        if self.attack:
            out.append(Weapon("own", "an attack" if self.attack != "brawling" else "teeth and claws", self.attack, pips(d.get("damage")) or self.usual_damage))
        elif self.person:
            for key, item in self.person.inventory.items():
                out += weapons_from(self.pack, key, item.name, item_rules(self.pack, item, self.atlas))
        if not out and (rules := self.pack.items.get(d.get("wields", ""))):  # as the story tells it
            out += [replace(w, name=called(w.name), item="") for w in weapons_from(self.pack, "own", rules["name"], rules)]
        if not out:
            skill = max(("firearms", "melee combat", "brawling", "missile weapons"), key=self.total)
            if skill in ("firearms", "missile weapons"):
                out.append(Weapon("own", "a shot", skill, self.usual_damage))
            elif skill == "melee combat":
                out.append(Weapon("own", "a blade", skill, 6, strength=True))
        if not self.attack:
            out.append(Weapon("fist", "a fist", "brawling", 0, strength=True))
        return {w.key: w for w in out}


OTHER_WORDS = {
    "stealth": "sneak", "athletics": "climb/jump", "deception": "con", "perception": "search", "insight": "investigation", "mechanics": "vehicle repair", "hacking": "computer interface/repair", "slicing": "computer interface/repair", "computer use": "computer interface/repair",
    "blaster": "firearms", "shooting": "firearms", "fighting": "melee combat", "driving": "vehicle operation", "flying": "piloting", "diplomacy": "persuasion", "lockpicking": "security", "first aid": "medicine",
}


def alike(pack: Pack) -> dict[str, str]:
    """Skills as other games call them."""
    return {w: pack.skills[s]["name"] for w, s in OTHER_WORDS.items()} | {bare(s["name"]): s["name"] for s in pack.skills.values()}
