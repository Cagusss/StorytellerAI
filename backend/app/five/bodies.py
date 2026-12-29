"""Everyone who can take part: the player's character, and people, monsters and summoned creatures with simpler numbers."""
from dataclasses import dataclass, field

from ..blows import called
from . import items as things
from .build import SHORT, SKILLS, Build
from .dice import most, value
from .pack import Pack

CONDITIONS = ("blinded", "charmed", "deafened", "frightened", "grappled", "incapacitated", "invisible", "paralyzed", "petrified", "poisoned", "prone", "restrained",
              "stunned", "unconscious")
HELPLESS = {"incapacitated", "paralyzed", "petrified", "stunned", "unconscious"}
THREAT_DAMAGE = {"": ("1d6", 1), "ordinary": ("1d6", 1), "trained": ("1d8+2", 1), "dangerous": ("2d6+3", 2), "monstrous": ("3d8+4", 2)}
THREAT_XP = {"": 25, "ordinary": 25, "trained": 100, "dangerous": 700, "monstrous": 2300}


@dataclass
class Weapon:
    """Anything an attack roll is made with."""

    key: str
    name: str
    ability: str = "str"
    dice: str = "1d4"
    type: str = "bludgeoning"
    ranged: bool = False
    props: list[str] = field(default_factory=list)
    mastery: str = ""
    kind: str = "weapon"  # weapon, unarmed, monster or spell
    group: str = "simple"
    trained: bool = True
    item: str = ""
    ref: str = ""  # what it is in the rules
    two_handed: bool = False
    pact: bool = False
    monk: bool = False
    bonus: int | None = None  # fixed, for creatures
    more: list = field(default_factory=list)  # further damage, for creatures
    adv_damage: list | None = None
    then: list = field(default_factory=list)
    light: bool = False

    def is_a(self, kind: str) -> bool:
        weapon = self.kind in ("weapon", "monster")
        match kind:
            case "any":
                return weapon or self.kind == "unarmed"
            case "attack":
                return True
            case "melee":
                return (weapon or self.kind == "unarmed") and not self.ranged
            case "ranged":
                return weapon and self.ranged
            case "unarmed" | "spell":
                return self.kind == kind
            case "finesse_or_ranged":
                return weapon and (self.ranged or "finesse" in self.props)
            case "two_handed":
                return weapon and not self.ranged and self.two_handed
            case "bow":
                return self.ref in ("longbow", "shortbow")
            case "pact":
                return self.pact
            case "monk":
                return self.monk or self.kind == "unarmed"
        return False


class Body:
    side = "party"
    id = name = ""
    kind = "humanoid"
    is_hero = False
    person = None

    def __init__(self, pack: Pack):
        self.pack = pack

    # what the two kinds provide
    hp: int
    max_hp: int
    temp: int
    effects: list[dict]

    def lasting(self) -> list[dict]:
        raise NotImplementedError

    def mods(self, kind: str):
        for m in self.lasting():
            if m["k"] == kind:
                yield m
        for e in self.effects:
            for m in e.get("mods", []):
                if m["k"] == kind:
                    yield {**m, "_effect": e, "_from": m.get("name") or e["name"]}

    def has(self, kind: str) -> bool:
        return next(self.mods(kind), None) is not None

    def effect(self, id_: str) -> dict | None:
        return next((e for e in self.effects if e["id"] == id_), None)

    @property
    def conditions(self) -> set[str]:
        out = {c for e in self.effects for c in e.get("conditions", [])} | self.noted()
        return out | ({"incapacitated"} if out & HELPLESS else set()) | ({"prone"} if "unconscious" in out else set())

    def noted(self) -> set[str]:
        """Conditions the story put on record."""
        return set()

    @property
    def able(self) -> bool:
        return self.hp > 0 and not self.conditions & HELPLESS and not self.has("gone")

    @property
    def bloodied(self) -> bool:
        return 0 < self.hp <= self.max_hp / 2

    @property
    def form(self) -> dict | None:
        e = next((e for e in self.effects if e.get("form")), None)
        return self.pack.monsters.get(e["form"]) if e else None


class Hero(Body):
    is_hero = True

    def __init__(self, id_: str, name: str, sheet, items: dict, pack: Pack, build: Build | None = None):
        super().__init__(pack)
        self.id, self.name, self.sheet, self.items = id_, name, sheet, items
        self.build = build or Build(sheet, items, pack)
        self.pb, self.level = self.build.pb, sheet.level
        self.effects = sheet.effects
        self.gear = {}
        for key, item in items.items():
            ref = things.ref_of(pack, item)
            if ref in pack.equipment:
                self.gear[key] = (item, pack.equipment[ref], ref)
        worn = [(i, e, r) for i, e, r in self.gear.values() if i.equipped and e.get("armor")]
        self.armor = next((e["armor"] for _, e, _ in worn if e["armor"]["kind"] != "shield"), None)
        self.shield = next((e["armor"] for _, e, _ in worn if e["armor"]["kind"] == "shield"), None)

    hp = property(lambda s: s.sheet.hp, lambda s, v: setattr(s.sheet, "hp", max(0, int(v))))
    temp = property(lambda s: s.sheet.temp_hp, lambda s, v: setattr(s.sheet, "temp_hp", max(0, int(v))))

    @property
    def max_hp(self) -> int:
        if (fixed := self.sheet.overrides.get("max_hp")) is not None:
            return max(1, fixed)
        return max(1, self.build.max_hp + sum(m["value"] for e in self.effects for m in e.get("mods", []) if m["k"] == "max_hp"))

    def noted(self):
        return {c for c in CONDITIONS if any(c == x.strip().casefold() for x in self.sheet.conditions)} | ({"unconscious"} if self.hp == 0 else set())

    def lasting(self):
        return self.build.mods

    def score(self, ability: str) -> int:
        if (form := self.form) and ability in ("str", "dex", "con"):
            return form["abilities"][list(SHORT).index(ability)]
        if form and not next((e for e in self.effects if e.get("form")), {}).get("own_mind", True):
            return form["abilities"][list(SHORT).index(ability)]
        return self.build.scores[ability]

    def mod(self, ability: str) -> int:
        return (self.score(ability) - 10) // 2

    def env(self, **more) -> dict:
        out = self.build.env(**more)
        return out | ({a: self.mod(a) for a in ("str", "dex", "con")} if self.form else {})

    def worn(self, when: str) -> bool | None:
        """Tests about armor; None if it isn't one."""
        if self.form:
            return {"unarmored": False, "no_shield": True, "armored": False, "no_heavy": True}.get(when)
        return {"unarmored": not self.armor, "armored": bool(self.armor), "no_shield": not self.shield, "no_heavy": not self.armor or self.armor["kind"] != "heavy"}.get(when)

    @property
    def clumsy(self) -> str:
        """Why their armor gets in the way, if it does."""
        if self.form:
            return ""
        if self.armor and self.armor["kind"] not in self.build.armor:
            return f"not trained in {self.armor['kind']} armor"
        return "not trained with shields" if self.shield and "shield" not in self.build.armor else ""

    def ac(self) -> int:
        if (fixed := self.sheet.overrides.get("armor_class")) is not None and not self.form:
            return fixed
        ok = lambda m: all(self._plain_test(w) for w in m.get("when", []))  # noqa: E731
        env = self.env()
        if form := self.form:
            total = form["ac"]
            ways = [value(m["value"], env) for m in self.mods("ac_base") if m.get("_effect") is None and "10+dex+wis" in str(m["value"])]
            total = max([total, *ways])
        else:
            ways = []
            if self.armor:
                ways.append(self.armor["base"] + min(self.mod("dex"), self.armor["dex"]) + (2 if self.shield else 0))
            else:
                ways.append(10 + self.mod("dex") + (2 if self.shield else 0))
            for m in self.mods("ac_base"):
                if ok(m):
                    ways.append(value(m["value"], env) + (2 if self.shield and m.get("shield") else 0))
            total = max(ways)
        total += sum(m["value"] for m in self.mods("ac") if ok(m))
        return max([total, *(m["value"] for m in self.mods("ac_min"))])

    def _plain_test(self, when: str) -> bool:
        if (worn := self.worn(when)) is not None:
            return worn
        if when.startswith("effect:"):
            return self.effect(when[7:]) is not None
        return self.able if when == "able" else self.bloodied if when == "bloodied" else False

    def speed(self) -> int:
        base = (self.build.kind or {}).get("speed", 30)
        if form := self.form:
            base = max(int(str(v).split()[0]) for v in form["speed"].values())
        env, factor = self.env(), 1
        for m in self.mods("speed"):
            if all(self._plain_test(w) for w in m.get("when", [])):
                if m["value"] in ("half", "double", "zero"):
                    factor *= {"half": 0.5, "double": 2, "zero": 0}[m["value"]]
                else:
                    base += value(m["value"], env)
        if light := [m["value"] for m in self.mods("speed_min")]:
            base = max(base, *light)
        elif self.armor and self.armor["strength"] > self.score("str") and not self.form and not self.has("quiet_armor"):
            base -= 10
        if self.conditions & {"grappled", "restrained", *HELPLESS}:
            factor = 0
        return max(0, int((base - 5 * self.sheet.exhaustion) * factor))

    def save_mod(self, ability: str) -> list[dict]:
        out = [{"name": SHORT[ability].capitalize(), "value": self.mod(ability)}]
        if ability in self.build.saves:
            out.append({"name": "Proficiency", "value": self.pb})
        if (form := self.form) and form.get("saves", {}).get(ability, -9) > sum(b["value"] for b in out):
            return [{"name": form["name"], "value": form["saves"][ability]}]
        return out

    def check_mod(self, skill: str, ability: str = "") -> tuple[str, list[dict]]:
        """(ability used, bonuses) for a skill or a bare ability."""
        ability = ability or SKILLS.get(skill) or "str"
        for m in self.mods("swap_ability"):
            if skill in m["skill"] and self.mod(m["ability"]) > self.mod(ability) and all(self._plain_test(w) for w in m.get("when", [])):
                ability = m["ability"]
        out = [{"name": SHORT[ability].capitalize(), "value": self.mod(ability)}]
        if skill in self.build.skills:
            twice = skill in self.build.expert
            out.append({"name": "Expertise" if twice else "Proficiency", "value": self.pb * (2 if twice else 1)})
        elif self.has("half_prof"):
            out.append({"name": "Jack of all trades", "value": self.pb // 2})
        if (form := self.form) and form.get("skills", {}).get(skill, -9) > sum(b["value"] for b in out):
            return ability, [{"name": form["name"], "value": form["skills"][skill]}]
        return ability, out

    def resist(self, kind: str) -> set[str]:
        """kind: resist or immune."""
        out = {t for m in self.mods(kind) if all(self._plain_test(w) for w in m.get("when", [])) for t in m["types"]}
        if kind == "resist":
            for g in self.build.grants:
                if any(m["k"] == "resist_choice" for m in g.node.get("mods", [])):
                    out |= set(g.picks.get("type", []))
            if self.has("ward_resist"):
                out |= {m["type"] for m in self.mods("ward")}
            out |= {t for e in self.effects if any(m["k"] == "resist_type_choice" for m in e.get("mods", [])) for t in [e.get("type")] if t}
        if form := self.form:
            out |= set(form.get("resist" if kind == "resist" else "immune", []))
        return out

    def immune_to(self) -> set[str]:
        return {n for m in self.mods("immune_condition") if all(self._plain_test(w) for w in m.get("when", [])) for n in m["names"]}

    @property
    def attack_count(self) -> int:
        fits = lambda m: "pact_weapon" not in m.get("when", [])  # noqa: E731
        return max([1, *(m["value"] for m in self.mods("attacks") if fits(m))])

    @property
    def is_monk(self) -> bool:
        return self.has("martial_arts") and not self.armor and not self.shield

    def weapons(self) -> dict[str, Weapon]:
        """Every weapon they carry, their fists, and whatever a beast form or a pact gives them."""
        out: dict[str, Weapon] = {}
        monk = self.is_monk
        die = self.build.table["martial"]
        if form := self.form:
            for i, w in enumerate(creature_weapons(form)):
                w.key = f"form:{i}"
                w.trained = True
                out[w.key] = w
            return out
        better = lambda *abilities: max(abilities, key=self.mod)  # noqa: E731
        fists = Weapon("unarmed", "Unarmed strike", better("str", "dex") if monk else "str", f"1d{die}" if monk else "1", kind="unarmed", monk=monk)
        if self.has("natural_weapons"):
            fists.dice, fists.ability, fists.type, fists.name = "1d6", self.build.casting or "str", "slashing", "Natural weapons"
        for m in self.mods("fist_die"):
            if most(m["value"], self.env()) > most(fists.dice, self.env()):
                fists.dice = m["value"]
        out["unarmed"] = fists
        for key, (item, gear, ref) in self.gear.items():
            if gear.get("weapon"):
                out[key] = self._weapon(key, item.name, gear["weapon"], ref, monk, die)
        if any(g.node.get("pact_weapon") for g in self.build.grants):
            ref = next((g.picks.get("weapon", ["longsword"]) for g in self.build.grants if g.node.get("pact_weapon")), ["longsword"])
            gear = self.pack.equipment[(ref or ["longsword"])[0]]
            pact = self._weapon("pact", f"Pact {gear['name'].lower()}", gear["weapon"], (ref or ["longsword"])[0], False, 0)
            pact.pact = pact.trained = True
            if self.mod("cha") > self.mod(pact.ability):
                pact.ability = "cha"
            out["pact"] = pact
        return out

    def _weapon(self, key, name, w: dict, ref: str, monk: bool, die: int) -> Weapon:
        props = w.get("props", [])
        ability = "dex" if w.get("ranged") and "thrown" not in props else "str"
        monk_weapon = monk and not w.get("ranged") and (w["group"] == "simple" or "light" in props)
        if "finesse" in props or monk_weapon:
            ability = max(("str", "dex"), key=self.mod)
        two = "two-handed" in props or ("versatile" in props and not self.shield)
        dice = w["two"] if two and w.get("two") else w["dice"]
        if monk_weapon and value(f"1d{die}", {}) > value(dice, {}):
            dice = f"1d{die}"
        made = Weapon(f"weapon:{key}" if key != "pact" else "pact", name, ability, dice, w["type"], bool(w.get("ranged")), props, w.get("mastery", "") if ref in self.build.masteries else "",
                      group=w["group"], trained=self.build.wields(w), item=key, ref=ref, two_handed=two, monk=monk_weapon, light="light" in props)
        for g in self.build.grants:
            if g.path == f"item/{key}":
                made.then = [*made.then, *g.node.get("hit", [])]
                if more := g.node.get("forge"):  # other properties than an ordinary one
                    made.props = [*made.props, *more["props"]]
                    if "finesse" in more["props"]:
                        made.ability = max(("str", "dex"), key=self.mod)
        if ref in ("club", "quarterstaff") and self.has("shillelagh"):
            made.ability, made.type = self.build.casting or "wis", "force"
            made.dice = ("1d8", "1d10", "1d12", "2d6")[self.env()["tier"] - 1]
        return made


def creature_weapons(info: dict) -> list[Weapon]:
    out = []
    for i, a in enumerate(info.get("acts", [])):
        if "bonus" in a and a.get("damage"):
            first, *more = a["damage"]
            out.append(Weapon(f"act:{i}", a["name"], "str", first[0], first[1], bool(a.get("ranged")), kind="monster", bonus=a["bonus"], more=more, adv_damage=a.get("adv_damage"), then=a.get("then", [])))
    return out


class Creature(Body):
    def __init__(self, id_: str, name: str, stats, pack: Pack, threat: str = "", person=None, side="foes"):
        super().__init__(pack)
        self.id, self.name, self.stats, self.threat, self.person, self.side = id_, name, stats, threat, person, side
        self.info = pack.monsters.get(stats.monster, {})
        self.kind = self.info.get("type", stats.kind)
        self.effects = stats.effects
        self.pb = self.info.get("pb", 2 + (stats.level - 1) // 4)
        self.level = stats.level

    hp = property(lambda s: s.stats.hp, lambda s, v: setattr(s.stats, "hp", max(0, min(int(v), 999))))
    temp = property(lambda s: s.stats.temp_hp, lambda s, v: setattr(s.stats, "temp_hp", max(0, int(v))))

    @property
    def max_hp(self) -> int:
        return self.stats.max_hp + sum(m["value"] for e in self.effects for m in e.get("mods", []) if m["k"] == "max_hp")

    @property
    def body(self) -> dict:
        return self.form or self.info

    def noted(self):
        return ({c for c in CONDITIONS if any(c == x.strip().casefold() for x in self.person.conditions)} if self.person else set()) | ({"unconscious"} if self.hp == 0 else set())

    def lasting(self):
        return []

    def score(self, ability: str) -> int:
        if body := self.body:
            return body["abilities"][list(SHORT).index(ability)]
        return self.stats.abilities.get(SHORT[ability], 10 + 2 * (self.level // 2))

    def mod(self, ability: str) -> int:
        return (self.score(ability) - 10) // 2

    def env(self, **more) -> dict:
        more.pop("ability", None)
        cast = max(self.mod("int"), self.mod("wis"), self.mod("cha"))
        out = dict.fromkeys(Build_names, 0) | {a: self.mod(a) for a in SHORT} | {
            "level": self.level, "pb": self.pb, "spell": cast, "caster_spell": cast, "tier": 1 + (self.level >= 5) + (self.level >= 11) + (self.level >= 17), "all": 999, "half": 0.5,
            "mark_die": 6, "target_type": ""}
        return out | more

    def ac(self) -> int:
        total = (self.form["ac"] if self.form else self.stats.defence)
        total += sum(m["value"] for m in self.mods("ac"))
        return max([total, *(m["value"] for m in self.mods("ac_min"))])

    def speed(self) -> int:
        return 0 if self.conditions & {"grappled", "restrained", *HELPLESS} else 30

    def save_mod(self, ability: str) -> list[dict]:
        saves = self.body.get("saves", {})
        return [{"name": SHORT[ability].capitalize(), "value": saves.get(ability, self.mod(ability))}]

    def check_mod(self, skill: str, ability: str = "") -> tuple[str, list[dict]]:
        ability = ability or SKILLS.get(skill) or "str"
        own = {**self.body.get("skills", {}), **self.stats.skills}
        return ability, [{"name": skill or SHORT[ability].capitalize(), "value": own.get(skill, self.mod(ability))}]

    def resist(self, kind: str) -> set[str]:
        out = {t for m in self.mods(kind) for t in m["types"]} | {x for x in self.body.get("resist" if kind == "resist" else "immune", [])}
        return out | {t for e in self.effects if any(m["k"] == "resist_type_choice" for m in e.get("mods", [])) for t in [e.get("type")] if t}

    def immune_to(self) -> set[str]:
        return {n for m in self.mods("immune_condition") for n in m["names"]} | set(self.info.get("immune_conditions", []))

    @property
    def xp(self) -> int:
        return self.info.get("xp", THREAT_XP.get(self.threat, 25))

    def weapons(self) -> list[Weapon]:
        if made := creature_weapons(self.body):
            return made
        if self.info and not self.stats.damage:
            return []
        dice = self.stats.damage or THREAT_DAMAGE[self.threat][0]
        if not self.stats.damage and (known := self.pack.equipment.get(self.stats.dice.get("wields", ""), {}).get("weapon")):  # as the story tells it
            own = f"{known['dice']}+{max(1, self.mod('dex' if known.get('ranged') else 'str'))}"  # someone dangerous hits at least as hard as before
            return [Weapon("hit", called(self.pack.equipment[self.stats.dice["wields"]]["name"]), "str", max(own, dice, key=lambda d: most(d, {}) + value(d, {}, lambda n, s: n)), known["type"], ranged=bool(known.get("ranged")), kind="monster", bonus=self.stats.attack)]
        return [Weapon("hit", "attack", "str", dice, self.stats.damage_type, kind="monster", bonus=self.stats.attack)]

    @property
    def attack_count(self) -> int:
        if self.stats.damage:
            return self.stats.attacks
        return 1 if self.body else THREAT_DAMAGE[self.threat][1]  # a known creature says itself when it has more


from .pack import KNOWN as Build_names  # noqa: E402  (every name a formula may use)
