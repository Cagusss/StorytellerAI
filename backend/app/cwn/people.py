"""Those who take part: their numbers, weapons, armor and implants."""
import re
from dataclasses import dataclass, field, replace

from ..blows import called
from ..five.dice import value
from ..rules import CWN_SKILLS, cwn_modifier
from .build import SHORT, Build
from .pack import Pack, load

CONDITIONS = ("prone", "unconscious", "stunned", "dazed", "blind", "mortally", "frail", "dying", "exhaust")
# Major injuries: d12, name, what it means; those without a name are only flesh wounds
INJURIES = {
    1: ("Torn apart inside", "It should have been the end. No healing by rest until prosthetic cyberware is implanted"), 2: ("Internal damage", "No healing by rest until prosthetic cyberware is implanted"),
    3: ("Brain damage", "Every check of the mind is 2 harder until prosthetic cyberware is implanted"), 4: ("Blinded", "4 less on attacks and on noticing things until cybereyes are implanted"),
    5: ("Gut wound", "Constitution counts 1 less until prosthetic cyberware is implanted"), 6: ("Ruined right leg", "Can only limp or crawl until a cyberlimb is implanted"), 7: ("Ruined left leg", "Can only limp or crawl until a cyberlimb is implanted"),
    8: ("Ruined right arm", "One working hand until a cyberlimb is implanted; no two-handed weapons"), 9: ("Ruined left arm", "One working hand until a cyberlimb is implanted; no two-handed weapons"), 10: ("Failing implants", "Implants can't be triggered until someone repairs them"),
}
MENDED_BY = {"prosthetic-cyber": ("torn apart inside", "internal damage", "brain damage", "gut wound"), "eyes": ("blinded",), "limb": ("ruined",)}
MACHINE = re.compile(r"\b(drone|robot|bot|turret|machine|android|mech|vehicle|car|camera)s?\b")
WIRED = re.compile(r"\b(cyber\w*|elite|operative|samurai|augmented|chromed?|borg|killer|hacker|netrunner|decker)s?\b")
ONLINE = re.compile(r"\b(hacker|netrunner|decker|avatar|demon|watchdog)s?\b")


@dataclass
class Weapon:
    key: str
    name: str
    skill: str
    damage: str
    attribute: str = "dex"  # str, dex, str-dex, none
    shock: int = 0
    shock_ac: int = 0
    trauma_die: str = ""
    trauma: int = 1
    tags: list[str] = field(default_factory=list)
    item: str = ""
    better: int = 0  # built-in bonus to hit

    ranged = property(lambda self: "melee" not in self.tags)
    grenade = property(lambda self: "grenade" in self.tags)
    lethal = property(lambda self: bool(self.trauma_die))
    two_handed = property(lambda self: "two-handed" in self.tags)


def item_rules(pack: Pack, item, atlas=None) -> dict:
    """What the rules know about something carried: its own card in the world, or the rules pack."""
    if item.ref in pack.items:
        return pack.items[item.ref]
    if atlas and (id_ := atlas.find("item", item.name)):
        if own := (atlas.data(id_).get("rules") or {}).get("cwn"):
            return own
    found = pack.find_item(item.name)
    return pack.items[found] if found else {}


def weapon_from(key: str, name: str, r: dict) -> Weapon:
    return Weapon(key, name, r.get("skill") or "shoot", str(r.get("damage") or "0"), r.get("attribute") or "dex", r.get("shock") or 0, r.get("shock_ac") or 0, r.get("trauma_die") or "", r.get("trauma") or 1, list(r.get("tags") or []), key)


class Body:
    is_hero = False
    side = "party"
    threat = ""
    person = None
    level = 1
    trauma_target = 6
    soak_most = 0
    trauma_extra = 0  # on the Trauma Die of their own attacks
    no_injury = True
    shock_free = shocking = False  # immune to Shock; their Shock works against any armor

    def __init__(self, id_: str, name: str, pack: Pack):
        self.id, self.name, self.pack = id_, name, pack
        self.defending = self.charging = False
        self.shielded = False  # ignores the first Shock of a round

    hp = property(lambda self: self.home.hp, lambda self, v: setattr(self.home, "hp", v))
    max_hp = property(lambda self: self.home.max_hp)
    effects = property(lambda self: self.home.effects)
    used = property(lambda self: self.home.used)
    temp_hp = property(lambda self: self.home.temp_hp, lambda self, v: setattr(self.home, "temp_hp", v))
    up = property(lambda self: self.hp > 0)
    soak = property(lambda self: max(0, self.soak_most - self.used.get("fight:soak", 0)))

    def has(self, what: str):
        return next((e for e in self.effects if e["id"] == what), None)

    def summed(self, what: str) -> int:
        return sum(e.get(what, 0) for e in self.effects)

    def armor(self, ranged: bool) -> int:
        return (self.ranged_ac if ranged else self.melee_ac) + self.summed("ac") + (2 if self.defending else 0) - (2 if self.charging else 0)

    def best(self) -> Weapon | None:
        """What they do most harm with, hits included."""
        ways = [w for w in self.weapons().values() if not w.grenade and value(w.damage, {}) and not self.hindered_by(w)]
        worth = lambda w: (self.to_hit(w) + 8) * (value(w.damage, {}) + self.adds(w)) * (1 + (w.trauma - 1) * 0.35 * w.lethal)  # noqa: E731
        return max(ways, key=worth, default=None)

    def hindered_by(self, w: Weapon) -> str:
        return ""


class Hero(Body):
    is_hero = True

    def __init__(self, name: str, sheet, items: dict, pack: Pack | None = None, atlas=None):
        super().__init__("player", name, pack or load())
        self.sheet = self.home = sheet
        self.items, self.atlas, self.level = items, atlas, sheet.level
        self.build = build = Build(sheet) if sheet.class_id else None
        self.skills = dict(build.skills) if build else {s: n for s, n in sheet.skills.items() if s in CWN_SKILLS}
        self.edges, self.foci = (set(build.edges), build.foci) if build else (set(), {})
        self.scores = dict(build.scores) if build else {k: sheet.abilities.get(n, 10) for k, n in SHORT.items()}
        self.rules = {k: item_rules(self.pack, i, atlas) for k, i in items.items()}
        self.implants = {i.ref or self.pack.find_item(i.name): k for k, i in items.items() if i.equipped and self.rules[k].get("kind") == "Cyberware"}
        self.hurts = " ".join(sheet.conditions).casefold()
        self.wire()
        self.wear()

    # --- attributes and implants ---

    def wire(self) -> None:
        have = self.implants
        own_con = self.scores["con"]
        for a, first, second in (("dex", "coordination-augment-i", "coordination-augment-ii"), ("str", "muscle-fiber-replacement-i", "muscle-fiber-replacement-ii"), ("cha", "aesthetic-augmentation-suite", "")):
            if second and second in have:
                self.scores[a] = max(18, self.scores[a])
            elif first in have:
                self.scores[a] = min(18, self.scores[a] + 2) if self.scores[a] >= 14 else 14
        permanent = sum(self.rules[k].get("strain", 0) for k in have.values())
        if "cybernetic-infrastructure-baseline" in have:
            permanent = max(0, permanent - max(0, 12 - own_con))
        self.permanent_strain = permanent
        self.most_strain = 20 if "full-body-conversion" in have else own_con

    room = property(lambda self: self.most_strain - self.permanent_strain - self.sheet.strain)

    def mod(self, a: str) -> int:
        n = self.build.modifier(a, self.scores[a]) if self.build else cwn_modifier(self.scores[a])
        if a == "cha" and self.foci.get("pop-idol") == 2:
            n = max(n, min(2, n + 1))
        if a == "con" and "gut wound" in self.hurts:
            n -= 1
        return n

    # --- armor ---

    def wear(self) -> None:
        worn = [(k, r) for k, r in self.rules.items() if self.items[k].equipped and r.get("kind") == "Armor"]
        suits, shields = [r for _, r in worn if not r.get("shield")], [r for _, r in worn if r.get("shield")]
        best = max(suits, key=lambda r: (r.get("ranged_ac") or 10) + (r.get("melee_ac") or 10), default={})
        base = max((self.rules[k].get("base_ac") or 0 for k in self.implants.values()), default=0)
        dex = self.mod("dex")
        self.ranged_ac = max(best.get("ranged_ac") or 10, base) + dex + (2 if shields else 0)
        self.melee_ac = max(best.get("melee_ac") or 10, base) + dex + (4 if shields else 0)
        if isinstance(own := self.sheet.overrides.get("armor_class"), int):
            self.ranged_ac = own
        self.soak_most = best.get("soak") or 0
        self.trauma_target = 6 + ("hard-to-kill" in self.edges) + (best.get("trauma_mod") or 0) + sum(self.rules[k].get("trauma_mod") or 0 for k in self.implants.values())
        self.shield = bool(shields)
        self.guarded = bool(shields) or bool({"dermal-armor-ii", "dermal-armor-iii"} & set(self.implants))  # from the first Shock of each round
        self.shock_free = "close-combatant" in self.foci
        self.shocking = "shocking-assault" in self.foci or self.foci.get("close-combatant") == 2
        self.trauma_extra = int("killing-blow" in self.edges)
        self.no_injury = "all-natural" in self.foci or "full-body-conversion" in self.implants

    def save(self, kind: str) -> int:
        """What a d20 has to reach."""
        best = {"physical": ("str", "con"), "evasion": ("dex", "int"), "mental": ("wis", "cha")}.get(kind)
        return max(2, 16 - self.level - (max(map(self.mod, best)) if best else 0))

    # --- checks ---

    def check_parts(self, skill: str) -> tuple[list[dict], int, str]:
        """(what is added, dice thrown of which two count, the attribute)"""
        attribute = max((SHORT_OF[a] for a in CWN_SKILLS[skill]), key=self.mod)
        parts = [{"name": SHORT[attribute], "value": self.mod(attribute)}, {"name": skill, "value": self.skills.get(skill, -1)} if skill in self.skills else {"name": "untrained", "value": -1}]
        if skill == "notice":
            parts += [{"name": n, "value": 1} for i, n in (("active-sense-processor", "sense processor"), ("eye-mod-tactical-view", "tactical view")) if i in self.implants]
            if "blinded" in self.hurts:
                parts.append({"name": "blinded", "value": -4})
        if "brain damage" in self.hurts and attribute in ("int", "wis", "cha"):
            parts.append({"name": "brain damage", "value": -2})
        dice = 2
        if self.build and self.build.gifts.get("specialist") == skill:
            dice += self.foci.get("specialist", 0)
        if skill == "heal" and "healer" in self.foci:
            dice = max(dice, 3)
        return [p for p in parts if p["value"]], dice, attribute

    def total(self, skill: str) -> int:
        return sum(p["value"] for p in self.check_parts(skill)[0])

    # --- attacks ---

    def attribute_of(self, w: Weapon) -> int:
        return max((self.mod(a) for a in w.attribute.split("-") if a in SHORT), default=0)

    def to_hit(self, w: Weapon) -> int:
        base = self.level if "on-target" in self.edges else self.level // 2
        expert = self.foci.get("armsmaster") == 2 and w.skill == "stab"
        return base + self.attribute_of(w) + self.skills.get(w.skill, -2) + w.better + expert + self.summed("hit") - 4 * ("blinded" in self.hurts)

    def adds(self, w: Weapon, shock=False) -> int:
        n = self.attribute_of(w) + (-(-self.level // 2) if "killing-blow" in self.edges else 0)
        if w.skill == "shoot" and "deadeye" in self.foci and not shock or w.skill == "stab" and "armsmaster" in self.foci and "blade" not in w.tags:
            n += max(0, self.skills.get(w.skill, 0))
        if "unarmed" in w.tags and not shock:
            n += max(0, self.skills.get("punch", 0))
        if shock and self.foci.get("shocking-assault") == 2:
            n += 2
        return n + (0 if shock else self.summed("damage"))

    def hindered_by(self, w: Weapon) -> str:
        return "needs two working hands" if w.two_handed and re.search(r"ruined (right|left) arm", self.hurts) else ""

    def weapons(self) -> dict[str, Weapon]:
        out: list[Weapon] = []
        for key, item in self.items.items():
            r = self.rules[key]
            if r.get("kind") == "Weapon" and r.get("damage") is not None and (item.equipped or "grenade" in (r.get("tags") or [])) and "implant" not in (r.get("tags") or []):
                w = weapon_from(key, item.name, r)
                if "launcher" in w.tags:  # loaded with ordinary fragmentation grenades
                    w.damage, w.trauma_die, w.trauma, w.tags = "2d6", "1d8", 2, [*w.tags, "grenade"]
                if "unarmed" not in w.tags and (w.damage != "0" or w.grenade):
                    out.append(w)
        if "limbgun" in self.implants:
            gun = weapon_from("limbgun", "Limbgun", self.pack.items["heavy-pistol"])
            gun.item, gun.better = "", 1
            out.append(gun)
        if "eye-mod-flechette-launcher" in self.implants:
            eye = weapon_from("eye", "Eye flechette", self.pack.items["eye-flechette"])
            eye.item = ""
            out.append(eye)
        blades = next((i for i in ("body-blades-ii", "body-blades-i") if i in self.implants), "")
        if blades:
            skill = max(("stab", "punch"), key=lambda s: self.skills.get(s, -2))
            second = blades.endswith("ii")
            out.append(Weapon("fist", "Body blades", skill, "2d6" if second else "1d8", "str-dex", 4 if second else 2, 15, "1d10" if second else "1d8", 3, ["melee", "blade"]))
        else:
            punch, trained = self.skills.get("punch", -1), self.foci.get("unarmed-combatant", 0)
            fist = Weapon("fist", "Fists", "punch", "1d2", "str-dex", tags=["melee", "unarmed"])
            if trained and punch >= 0:
                fist.damage = ("1d6", "1d8", "1d10", "1d12", "1d12+1")[punch]
                fist.shock, fist.shock_ac = (punch, 15) if punch else (0, 0)
                fist.trauma_die, fist.trauma = "1d8" if trained == 2 else "1d6", 2
            if self.has("shock-fists"):
                fist.damage += "+1d8"
            out.append(fist)
        return {w.key: w for w in out}


SHORT_OF = {v: k for k, v in SHORT.items()}


def block_for(pack: Pack, name: str, role: str, threat: str) -> dict:
    """The ready numbers that fit someone best: by what they are, as long as that suits how dangerous they are."""
    usual = pack.npcs[pack.own["threats"].get(threat, "street-thug")]
    who = f"{name} {role}".casefold()
    for words, id_ in pack.own["kinds"]:
        if re.search(rf"\b({words})s?\b", who) and (not threat or abs(pack.npcs[id_]["hd"] - usual["hd"]) <= 2):
            return pack.npcs[id_]
    return usual


class Npc(Body):
    def __init__(self, id_: str, name: str, stats, pack: Pack, threat="", person=None, side="foes", atlas=None):
        super().__init__(id_, name, pack)
        self.stats = self.home = stats
        self.threat, self.person, self.side, self.atlas = threat, person, side, atlas
        self.block = block = {**block_for(pack, name, person.role if person else "", threat), **stats.dice}
        self.level = max(1, stats.level)
        self.ranged_ac = stats.defence
        self.melee_ac = max(1, stats.dice["melee_ac"] if "melee_ac" in stats.dice else stats.defence + block["melee_ac"] - block["ranged_ac"])
        self.soak_most, self.trauma_target, self.skill = block["soak"], block["trauma_target"], block["skill"]
        self.guarded = self.shield = False

    @property
    def machine(self) -> bool:
        return bool(MACHINE.search(self.about))

    wired = property(lambda self: self.machine or bool(WIRED.search(self.about)))
    online = property(lambda self: bool(ONLINE.search(self.about)))

    @property
    def about(self) -> str:
        return f"{self.name} {self.person.role if self.person else ''} {self.block['weapon'] if self.stats.dice else ''} {self.block['name'] if self.stats.dice else ''}".casefold()

    def save(self, kind: str) -> int:
        return self.block.get("save") or max(2, 15 - self.level // 2)

    def to_hit(self, w: Weapon) -> int:
        return self.stats.attack + self.summed("hit")

    def adds(self, w: Weapon, shock=False) -> int:
        return self.block.get("adds", 0)

    def weapons(self) -> dict[str, Weapon]:
        b, out = self.block, []
        for key, item in (self.person.inventory if self.person else {}).items():
            r = item_rules(self.pack, item, self.atlas)
            tags = r.get("tags") or []
            if r.get("kind") == "Weapon" and r.get("damage") and "grenade" not in tags and "unarmed" not in tags and "trap" not in tags:
                out.append(weapon_from(key, item.name, r))
        if not out and not self.stats.damage and (r := self.pack.items.get(b.get("wields", ""))):  # as the story tells it
            out.append(replace(weapon_from("own", called(r["name"]), r), item=""))
        if not out or self.stats.damage:
            melee = bool(b.get("shock")) or b["weapon"].casefold() in ("bite", "unarmed", "claws")
            shock = b.get("shock") or {}
            out.append(Weapon("own", b["weapon"].split(",")[0], "stab" if melee else "shoot", self.stats.damage or b["damage"], "none", shock.get("damage", 0), shock.get("ac", 0), b["trauma_die"], b["trauma_rating"], ["melee"] if melee else []))
        return {w.key: w for w in out}
