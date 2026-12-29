"""Everyone at the table under the Pathfinder rules: the player's character, and everyone else with simpler numbers."""
import re
from dataclasses import dataclass, field

from ..blows import called
from .build import SAVES, SHORT, SKILLS, Build, aslist
from .values import holds, number, show

CONDITIONS = ("blinded", "clumsy", "concealed", "confused", "controlled", "dazzled", "deafened", "doomed", "drained", "dying", "enfeebled", "fascinated", "fatigued", "fleeing", "frightened", "grabbed", "hidden", "immobilized",
              "invisible", "off-guard", "paralyzed", "petrified", "prone", "quickened", "restrained", "sickened", "slowed", "stunned", "stupefied", "unconscious", "wounded")
VALUED = {"clumsy", "doomed", "drained", "dying", "enfeebled", "frightened", "sickened", "slowed", "stunned", "stupefied", "wounded"}
HELPLESS = {"paralyzed", "petrified", "unconscious", "controlled"}
PHYSICAL = {"bludgeoning", "piercing", "slashing"}
HARMFUL = {c for c in CONDITIONS if c not in ("quickened", "invisible", "concealed", "hidden")}
# Bonuses everyone gets with their level, in place of magic runes: the "automatic bonus progression" of the rules.
AUTO = {"attack": ((2, 1), (10, 2), (16, 3)), "dice": ((4, 1), (12, 2), (19, 3)), "ac": ((5, 1), (11, 2), (18, 3)), "saves": ((8, 1), (14, 2), (20, 3)), "perception": ((7, 1), (13, 2), (19, 3))}
RUNES = {"flaming": ("1d6", "fire"), "frost": ("1d6", "cold"), "shock": ("1d6", "electricity"), "corrosive": ("1d6", "acid"), "thundering": ("1d6", "sonic"), "holy": ("1d4", "spirit"), "unholy": ("1d4", "spirit"), "wounding": ("1d6", "persistent bleed"),
         "decaying": ("1d4", "void"), "astral": ("1d6", "spirit")}


def auto(kind: str, level: int) -> int:
    return max([0, *(n for at, n in AUTO[kind] if level >= at)])


@dataclass
class Weapon:
    key: str
    name: str
    dice: int = 1
    die: int = 4
    type: str = "bludgeoning"
    category: str = "unarmed"
    group: str = "brawling"
    traits: list[str] = field(default_factory=list)
    ranged: bool = False
    range: int = 0
    reload: int = 0
    base: str = ""
    item: str = ""
    hands: int = 1
    potency: int = 0
    striking: int = 0
    runes: list[str] = field(default_factory=list)
    splash: int = 0
    bonus: int | None = None  # fixed, for creatures
    damage: list = field(default_factory=list)  # fixed, for creatures: [formula, type, category]
    then: list = field(default_factory=list)
    text: str = ""
    eats: bool = False  # used up by the attack, such as a bomb
    pool: str = ""  # counted by day or hour instead, such as an alchemist's vials
    ability: int | None = None  # the modifier of whoever really strikes, such as an eidolon
    tags: set = field(default_factory=set)

    def has(self, trait: str) -> bool:
        return trait in self.traits

    def size(self, trait: str) -> int:
        """The die of "deadly-d10" or "fatal-d12"."""
        return next((int(m[1]) for t in self.traits if (m := re.match(rf"{trait}-d(\d+)", t))), 0)

    def facts(self) -> set[str]:
        return {"item:type:weapon", f"item:category:{self.category}", f"item:group:{self.group}", f"item:base:{self.base}", f"item:slug:{self.base or self.key}", f"item:damage:type:{self.type}", f"item:damage:die:faces:{self.die}",
                "item:ranged" if self.ranged else "item:melee", f"item:hands-held:{self.hands}", *(f"item:trait:{t}" for t in self.traits), *(f"item:trait:{t.rsplit('-', 1)[0]}" for t in self.traits if re.search(r"-d?\d+$", t)),
                *(f"item:tag:{t}" for t in self.tags), *(["item:magical"] if self.potency else []), *(["item:thrown"] if any(t.startswith("thrown") for t in self.traits) else []), "item:equipped"}


def together(parts: list[dict]) -> list[dict]:
    """Of each type only the best bonus and the worst penalty count. Untyped ones all do."""
    out = []
    best: dict[tuple[str, bool], dict] = {}
    for p in parts:
        if not p["value"]:
            continue
        if p.get("type") in (None, "", "untyped"):
            out.append(p)
            continue
        key = (p["type"], p["value"] > 0)
        if key not in best or abs(p["value"]) > abs(best[key]["value"]):
            best[key] = p
    return out + list(best.values())


class Body:
    is_hero = False
    person = None
    side = "foes"
    threat = ""

    # --- effects and conditions ---

    def effect(self, id_: str) -> dict | None:
        return next((e for e in self.effects if e["id"] == id_), None)

    def cond(self, name: str) -> int:
        """The value of a condition; 1 for one without a value, 0 when they don't have it."""
        value = max([0, *(e["cond"][name] for e in self.effects if name in e.get("cond", {}))])
        if not value and name == "off-guard" and any(self.cond(c) for c in ("grabbed", "restrained", "paralyzed", "unconscious", "prone")):
            return 1
        return value

    @property
    def conditions(self) -> set[str]:
        return {c for e in self.effects for c in e.get("cond", {}) if e["cond"][c]}

    @property
    def able(self) -> bool:
        return self.hp > 0 and not self.conditions & HELPLESS

    def has(self, name: str) -> bool:
        return self.effect(name) is not None

    def worse(self, kind: str) -> list[dict]:
        """What conditions do to a number. `kind`: ac, attack-str, attack-dex, spell-attack, dc, fortitude, a skill's attribute…"""
        c = self.cond
        out = [{"name": n, "type": "status", "value": -c(n.casefold())} for n in ("Frightened", "Sickened")]
        ability = {"ac": "dex", "attack-str": "str", "attack-dex": "dex", "fortitude": "con", "reflex": "dex", "will": "wis", "perception": "wis", "dc": "mind", "spell-attack": "mind"}.get(kind, kind)
        if ability == "dex":
            out.append({"name": "Clumsy", "type": "status", "value": -c("clumsy")})
        if ability == "str":
            out.append({"name": "Enfeebled", "type": "status", "value": -c("enfeebled")})
        if ability == "con":
            out.append({"name": "Drained", "type": "status", "value": -c("drained")})
        if ability in ("int", "wis", "cha", "mind"):
            out.append({"name": "Stupefied", "type": "status", "value": -c("stupefied")})
        if c("fatigued") and kind in ("ac", "fortitude", "reflex", "will"):
            out.append({"name": "Fatigued", "type": "status", "value": -1})
        if c("unconscious") and kind in ("ac", "reflex", "perception"):
            out.append({"name": "Unconscious", "type": "status", "value": -4})
        if kind == "ac" and c("off-guard"):
            out.append({"name": "Off-guard", "type": "circumstance", "value": -2})
        if kind.startswith("attack") and c("prone"):
            out.append({"name": "Prone", "type": "circumstance", "value": -2})
        if kind == "perception":
            out.append({"name": "Fascinated", "type": "status", "value": -2 * c("fascinated")})
            out.append({"name": "Blinded", "type": "status", "value": -4 * c("blinded")})
        return [p for p in out if p["value"]]

    def boosts(self, kinds: set[str], facts: set[str] = frozenset()) -> list[dict]:
        """Bonuses and penalties from what is going on, such as Bless."""
        return [{"name": e["name"], "type": m.get("type", "status"), "value": m["value"]} for e in self.effects for m in e.get("mods", []) if kinds & set(aslist(m["on"])) and holds(m.get("when"), facts)]

    def dc(self, stat: str) -> int:
        return 10 + sum(p["value"] for p in self.stat(stat))


class Hero(Body):
    is_hero = True
    side = "party"

    def __init__(self, id_: str, name: str, sheet, items: dict, pack):
        self.id, self.name, self.sheet, self.items, self.pack = id_, name, sheet, items, pack
        self.build = Build(sheet, items, pack)
        self.level, self.attributes, self.ranks = self.build.level, self.build.attributes, self.build.ranks
        self.traits = set(self.build.traits) | {"humanoid"}
        self._gear()

    # --- hit points live on the sheet ---

    hp = property(lambda self: self.sheet.hp, lambda self, v: setattr(self.sheet, "hp", v))
    temp = property(lambda self: self.sheet.temp_hp, lambda self, v: setattr(self.sheet, "temp_hp", v))
    effects = property(lambda self: self.sheet.effects)

    @property
    def max_hp(self) -> int:
        if "max_hp" in self.sheet.overrides:
            return int(self.sheet.overrides["max_hp"])
        b = self.build
        base = max(b.ancestry["hp"], int(b.numbers.get("system.attributes.ancestryhp", 0)))
        more = sum(m["value"] for m in self.flat({"hp"}, set()))
        return max(1, base + (b.cls["hp"] + self.attributes["con"]) * self.level + int(more) - self.cond("drained") * self.level)

    # --- things in use ---

    def _gear(self) -> None:
        self.armor, self.shield, self.held = None, None, []
        for key, item in self.items.items():
            ref, node, runes = known(self.pack, item)
            if not node or not item.equipped:
                continue
            if node.get("armor") and not self.armor:
                self.armor = (key, node, runes)
            elif node.get("shield") and not self.shield:
                self.shield = (key, node)
            elif node.get("weapon"):
                self.held.append((key, item, ref, node, runes))

    @property
    def shield_left(self) -> int:
        return max(0, self.shield[1]["shield"]["hp"] - self.sheet.used.get(f"shield:{self.shield[0]}", 0)) if self.shield else 0

    def worn(self) -> set[str]:
        out = set()
        if self.armor:
            a = self.armor[1]
            out |= {"self:armored", f"armor:category:{a['armor']['category']}", f"armor:group:{a['armor']['group']}", f"self:armor:slug:{self.armor[0]}", *(f"armor:trait:{t}" for t in a.get("traits", []))}
        else:
            out |= {"armor:category:unarmored"}
        if self.shield:
            out.add("self:shield:equipped")
            if self.has("raised-shield"):
                out.add("self:shield:raised")
        return out

    @property
    def vials(self) -> int:
        return 2 + max(0, self.attributes["int"])

    # --- rules that count while playing ---

    def facts(self) -> set[str]:
        out = self.build.facts | self.worn()
        for e in self.effects:
            out |= {f"self:effect:{e['id']}", *(f"self:condition:{c}" for c, v in e.get("cond", {}).items() if v), *(f"self:condition:{c}:{v}" for c, v in e.get("cond", {}).items()), *e.get("facts", [])}
        if self.cond("off-guard"):
            out.add("self:condition:off-guard")
        if self.hp <= self.max_hp_quick / 2:
            out.add("self:hp-percent:50")
        return out | {f"self:hp-percent:{int(100 * self.hp / max(1, self.max_hp_quick))}"}

    max_hp_quick = property(lambda self: self.sheet.max_hp)

    def rules(self, key: str, selectors: set[str], facts: set[str]):
        for r, g in self.build.mods:
            if r["key"] == key and selectors & {str(self.build.filled(s, g)) for s in aslist(r.get("selector") or r.get("selectors") or [])} and holds(self.build.filled(r.get("predicate"), g), facts):
                yield r, g

    def flat(self, selectors: set[str], facts: set[str], more: dict | None = None, extra: list | None = None) -> list[dict]:
        """FlatModifier rules as parts, after other rules have changed them."""
        facts = facts | self.facts() if selectors != {"hp"} else self.build.facts
        out = list(extra or [])
        for r, g in self.rules("FlatModifier", selectors, facts):
            if r.get("type") == "ability":
                value = self.attributes.get(r.get("ability", ""), 0)
            else:
                value = self.build.value(r.get("value", 0), g, more)
            if isinstance(value, (int, float)) and value:
                out.append({"name": name_of(r, g), "type": r.get("type", "untyped"), "value": int(value), "slug": r.get("slug") or re.sub(r"\W+", "-", name_of(r, g).casefold()), "kind": r.get("damageType"), "category": r.get("damageCategory"), "crit": r.get("critical")})
        for r, g in self.rules("AdjustModifier", selectors, facts):
            change = self.build.value(r.get("value", 0), g, more)
            for p in out:
                if isinstance(change, (int, float)) and (not r.get("slug") or p.get("slug") == r["slug"]):
                    p["value"] = int({"upgrade": max(p["value"], change), "multiply": p["value"] * change, "add": p["value"] + change, "override": change, "subtract": p["value"] - change, "downgrade": min(p["value"], change)}.get(r.get("mode"), p["value"]))
        return out

    def prof(self, rank: int) -> int:
        return self.level + 2 * rank if rank else self.untrained

    @property
    def untrained(self) -> int:
        return 0

    def stat(self, name: str, facts: set[str] = frozenset()) -> list[dict]:
        """The parts of a check: a skill, a save, perception, "class" or "spell"."""
        name = name.casefold() if name.casefold() in SKILLS else name
        b, auto_ = self.build, self.sheet.auto_bonus
        rank = b.ranks.get(name, 0)
        ability = SKILLS.get(name) or SAVES.get(name) or {"perception": "wis", "class": b.key}.get(name, "int")
        kinds = {name, "check", *({"skill-check", f"{ability}-based", f"{ability}-skill-check"} if name in SKILLS or name.endswith("Lore") else {"saving-throw"} if name in SAVES else set())}
        out = [{"name": SHORT[ability].capitalize(), "type": "ability", "value": self.attributes[ability]}]
        if rank:
            out.append({"name": f"{('Untrained', 'Trained', 'Expert', 'Master', 'Legendary')[rank]}", "type": "proficiency", "value": self.prof(rank)})
        elif more := sum(int(p["value"]) for p in self.flat({name, "skill-check"}, facts | {"proficiency:untrained"}) if "improvisation" in str(p.get("slug"))):
            out.append({"name": "Untrained improvisation", "type": "proficiency", "value": more})
        if auto_ and name in SAVES and auto("saves", self.level):
            out.append({"name": "Growing strength", "type": "item", "value": auto("saves", self.level)})
        if auto_ and name == "perception" and auto("perception", self.level):
            out.append({"name": "Growing strength", "type": "item", "value": auto("perception", self.level)})
        if name in ("acrobatics", "stealth", "thievery", "athletics") and self.armor and self.attributes["str"] < self.armor[1]["armor"]["strength"]:
            out.append({"name": "Armor", "type": "armor", "value": -abs(self.armor[1]["armor"]["penalty"])})
        asked = facts | {f"check:statistic:{name}", f"proficiency:{('untrained', 'trained', 'expert', 'master', 'legendary')[rank]}"}
        out += [p for p in self.flat(kinds, asked) if "improvisation" not in str(p.get("slug"))]
        kind = name if name in SAVES or name == "perception" else ability
        return together(out + self.worse(kind) + self.boosts(kinds, asked))

    def better(self, selectors: set[str], outcome: str, facts: set[str]) -> str:
        """Rules that turn a success into a critical success and so on."""
        order = ("critical failure", "failure", "success", "critical success")
        short = {"critical failure": "criticalFailure", "critical success": "criticalSuccess"}
        at = order.index(outcome)
        for r, _ in self.rules("AdjustDegreeOfSuccess", selectors, facts | self.facts()):
            change = (r.get("adjustment") or {}).get(short.get(outcome, outcome)) or (r.get("adjustment") or {}).get("all")
            if change:
                new = {"one-degree-better": at + 1, "two-degrees-better": at + 2, "one-degree-worse": at - 1, "two-degrees-worse": at - 2}.get(change)
                new = order.index(change[3:].replace("-", " ")) if new is None and change.startswith("to-") and change[3:].replace("-", " ") in order else new
                if new is not None:
                    at = max(0, min(3, new))
                    break
        return order[at]

    # --- armor class ---

    def ac(self, facts: set[str] = frozenset()) -> int:
        return 10 + sum(p["value"] for p in self.ac_parts(facts))

    def ac_parts(self, facts: set[str] = frozenset()) -> list[dict]:
        if "armor_class" in self.sheet.overrides:
            return [{"name": "Set by hand", "value": int(self.sheet.overrides["armor_class"]) - 10}]
        a = self.armor[1]["armor"] if self.armor else {"ac": 0, "cap": 99, "category": "unarmored"}
        runes = self.armor[2] if self.armor else {}
        cap = 99 if a["cap"] is None else a["cap"]
        potency = max(runes.get("potency", 0), auto("ac", self.level) if self.sheet.auto_bonus else 0)
        out = [{"name": "Dexterity", "type": "ability", "value": min(self.attributes["dex"], cap)}, {"name": "Training", "type": "proficiency", "value": self.prof(self.ranks.get(a["category"], 0))},
               {"name": self.armor[1]["name"] if self.armor else "Growing strength", "type": "item", "value": a["ac"] + potency}]
        if self.has("raised-shield") and self.shield and self.shield_left:
            out.append({"name": "Raised shield", "type": "circumstance", "value": self.shield[1]["shield"]["ac"]})
        return together(out + self.flat({"ac"}, facts) + self.worse("ac") + self.boosts({"ac"}, facts))

    def speed(self) -> int:
        base = self.build.ancestry["speed"]
        parts = [p for p in self.flat({"land-speed", "speed", "all-speeds"}, set())] + self.boosts({"speed"})
        slow = -abs(self.armor[1]["armor"]["speed"]) if self.armor else 0
        if self.armor and self.attributes["str"] >= self.armor[1]["armor"]["strength"]:
            slow = min(0, slow + 5)
        return max(5, base + slow + sum(p["value"] for p in together(parts)))

    def speeds(self) -> list[str]:
        out = []
        for r, g in self.build.mods:
            if r["key"] == "BaseSpeed" and holds(r.get("predicate"), self.facts()):
                out.append(f"{r.get('selector')} {int(self.build.value(r.get('value', 0), g) or 0)}")
        return list(dict.fromkeys(out))

    def resists(self, key: str = "Resistance") -> list[tuple[str, int]]:
        out = []
        facts = self.facts()
        for r, g in self.build.mods:
            if r["key"] == key and holds(self.build.filled(r.get("predicate"), g), facts):
                value = self.build.value(r.get("value", 0), g)
                out += [(str(t), int(value or 0)) for t in aslist(self.build.filled(r["type"], g))]
        out += [(t, n) for e in self.effects for t, n in e.get("resist" if key == "Resistance" else "weak", [])]
        return out

    # --- weapons ---

    def weapons(self) -> dict[str, Weapon]:
        out: dict[str, Weapon] = {}
        two = len(self.held) == 1 and not self.shield
        for key, item, ref, node, runes in self.held:
            w = node["weapon"]
            traits = list(node.get("traits", []))
            die, hands = int(str(w["die"]).lstrip("d") or 4) if w["die"] else 4, w["hands"]
            if two and (big := next((int(m[1]) for t in traits if (m := re.match(r"two-hand-d(\d+)", t))), 0)):
                die, hands = big, 2
            base = node.get("base", ref)
            out[key] = Weapon(key, item.name, w["dice"] or 1, die, w["type"], w["category"], w["group"] or "", traits, bool(w["range"]) and not any(t == "thrown" for t in traits), w["range"], int(w["reload"]) if str(w["reload"]).isdigit() else 0, base, key, hands,
                              max(runes.get("potency", 0), w["potency"]), max(runes.get("striking", 0), w["striking"]), [*w["property"], *runes.get("property", [])], w.get("splash", 0), eats="consumable" in traits, tags=set(node.get("tags", [])))
            if thrown := next((t for t in traits if t.startswith("thrown")), ""):
                far = int(thrown.partition("-")[2] or w["range"] or 20)
                if not w["range"]:
                    out[f"{key}/thrown"] = Weapon(**{**out[key].__dict__, "key": f"{key}/thrown", "name": f"{item.name}, thrown", "ranged": True, "range": far})
                else:
                    out[key].ranged = True
        fist = Weapon("fist", "Fist", 1, 6 if "feature:powerful-fist" in self.build.facts else 4, traits=["agile", "finesse", "nonlethal", "unarmed"], base="fist")
        out["fist"] = fist
        if self.sheet.class_id == "alchemist":
            kind = next((v for g in self.build.grants for v in g.picks.values() if v in ("acid", "cold", "electricity", "fire")), "acid")
            out["vial"] = Weapon("vial", "Versatile vial", 1 + (self.level >= 4) + (self.level >= 12) + (self.level >= 18), 6, kind, "martial", "bomb", ["bomb", "splash"], True, 20, 0, "alchemical-bomb", "", 1, splash=1 + (self.level >= 4) + (self.level >= 12) + (self.level >= 18), eats=True, pool="hour:vials")
        if e := next((g for g in self.build.grants if "summoner-eidolon" in g.node.get("tags", [])), None):
            might = 4 + (self.level >= 5) + (self.level >= 15) + (self.level >= 20)
            out["eidolon"] = Weapon("eidolon", e.name, 1, 8, traits=["unarmed", "magical"], base="eidolon", hands=0, ability=might)
            out["eidolon-quick"] = Weapon("eidolon-quick", f"{e.name}, second attack", 1, 6, traits=["agile", "finesse", "unarmed", "magical"], base="eidolon", hands=0, ability=might)
        for key, (name, die, kind, traits) in self.pack.own.get("stance_strikes", {}).items():
            if self.has(key):
                out[key] = Weapon(key, name, 1, die, kind, traits=list(traits), base=key, hands=0)
        facts = self.facts()
        for i, (r, g) in enumerate(self.build.mods):
            if r["key"] == "Strike" and not r.get("fist") and holds(self.build.filled(r.get("predicate"), g), facts):
                d = (r.get("damage") or {}).get("base") or {}
                name = name_of(r, g)
                out[f"own{i}"] = Weapon(f"own{i}", str(self.build.filled(r.get("name") or name, g)).replace("PF2E.", "").strip() or name, int(self.build.value(d.get("dice", 1), g) or 1), int(re.sub(r"\D", "", str(self.build.filled(d.get("die", "d4"), g))) or 4),
                                        str(self.build.filled(d.get("damageType", "bludgeoning"), g)), r.get("category", "unarmed"), r.get("group") or "brawling", [t for t in aslist(self.build.filled(r.get("traits", []), g)) if isinstance(t, str)], bool(r.get("range")),
                                        (r.get("range") or {}).get("increment", 0) if isinstance(r.get("range"), dict) else 0, base=str(r.get("baseType") or r.get("slug") or ""), hands=0)
        for w in out.values():
            for r, g in self.build.mods:
                if r["key"] == "AdjustStrike" and r.get("mode") == "add" and r.get("property") in ("weapon-traits", "traits", "property-runes") and holds(self.build.filled(r.get("predicate"), g), facts) and holds(self.build.filled(r.get("definition"), g), w.facts()):
                    value = self.build.filled(r.get("value"), g)
                    if isinstance(value, str):
                        (w.runes if r["property"] == "property-runes" else w.traits).append(value)
        return out

    def rank_with(self, w: Weapon) -> int:
        rank = self.ranks.get(w.category, 0)
        if w.group in ("firearm", "crossbow"):
            rank = max(rank, self.ranks.get(f"{w.category}-firearms-crossbows", 0))
        if w.group == "bomb":
            rank = max(rank, self.ranks.get("weapon-base-alchemical-bomb", 0))
        facts = w.facts() | self.build.facts
        for definition, value in self.build.special:
            if holds(definition, facts):
                rank = max(rank, self.ranks.get(value, 0) if isinstance(value, str) and value in self.ranks else int(self.build.value(value) or 0))
        return rank

    def ability_for(self, w: Weapon) -> str:
        if w.ranged and not w.has("brutal"):
            return "dex"
        return "dex" if w.has("finesse") and self.attributes["dex"] > self.attributes["str"] else "str"

    def selectors(self, w: Weapon, what: str) -> set[str]:
        way = "ranged" if w.ranged else "melee"
        if what == "damage":
            return {"damage", "strike-damage", "attack-damage", "weapon-damage" if w.category != "unarmed" else "unarmed-damage", f"{way}-strike-damage", f"{way}-damage", f"{w.group}-weapon-group-damage", f"{w.base}-damage", f"{w.base}-base-damage", *(["own-damage"] if w.key.startswith("own") else [])}
        return {"attack", "attack-roll", "strike-attack-roll", "check", f"{way}-attack-roll", f"{way}-strike-attack-roll", f"{w.group}-group-attack-roll", f"{w.base}-attack", *(["unarmed-attack", "unarmed-attack-roll"] if w.category == "unarmed" else ["weapon-attack-roll"])}

    def to_hit(self, w: Weapon, facts: set[str]) -> list[dict]:
        rank, ability = self.rank_with(w), self.ability_for(w)
        facts = facts | w.facts() | {f"item:proficiency:rank:{rank}"}
        own = self.build.attributes.get("int", 0) if "check:substitution:devise-a-stratagem" in facts and (w.has("agile") or w.has("finesse") or w.ranged) else -9
        if w.ability is not None:
            own = max(own, w.ability)
        out = [{"name": w.name if w.ability is not None else "Intelligence" if own > self.attributes[ability] else SHORT[ability].capitalize(), "type": "ability", "value": max(own, self.attributes[ability])}, {"name": ("Untrained", "Trained", "Expert", "Master", "Legendary")[rank], "type": "proficiency", "value": self.prof(rank)}]
        if potency := max(w.potency, auto("attack", self.level) if self.sheet.auto_bonus else 0):
            out.append({"name": "Magic" if w.potency >= potency else "Growing strength", "type": "item", "value": potency})
        kinds = self.selectors(w, "attack")
        return together(out + self.flat(kinds, facts, self.context(w)) + self.worse("attack-dex" if ability == "dex" else "attack-str") + self.boosts(kinds, facts))

    def dice_of(self, w: Weapon) -> int:
        return w.dice + max(w.striking, auto("dice", self.level) if self.sheet.auto_bonus else 0) if not w.eats else w.dice

    def context(self, w: Weapon) -> dict:
        """What values can ask about the weapon."""
        n = self.dice_of(w)
        return {"weapon.system.damage.dice": n, "weapon.system.runes.striking": n - 1, "weapon.system.runes.potency": w.potency, "weapon.level": self.level, "actor.system.attributes.classDC.totalModifier": self.prof(self.ranks["class"]) + self.attributes[self.build.key],
                **{f"conditions.{e}.value": self.cond(e) for e in ("frightened", "wounded", "doomed", "cursebound")}, "system.attributes.shield.ac": self.shield[1]["shield"]["ac"] if self.shield else 0}

    def harm(self, w: Weapon, facts: set[str], crit=False) -> tuple[list[dict], list[dict]]:
        """(dice as {n, sides, type, category, crit}, fixed parts) of a hit."""
        might = self.attributes["str"] if w.ability is None else w.ability
        ability = "str" if not w.ranged or any(t.startswith("thrown") for t in w.traits) else ""
        rank = self.rank_with(w)
        facts = facts | w.facts() | {f"item:proficiency:rank:{rank}"}
        n, die = self.dice_of(w), w.die
        if crit and (fatal := w.size("fatal")):
            die = fatal
        dice = [{"n": n, "sides": die, "type": w.type}]
        flat = []
        if ability:
            flat.append({"name": "Strength", "type": "ability", "value": might})
        elif w.has("propulsive"):
            flat.append({"name": "Strength", "type": "ability", "value": self.attributes["str"] // 2 if self.attributes["str"] > 0 else self.attributes["str"]})
        kinds = self.selectors(w, "damage")
        context = self.context(w)
        flat += [p for p in self.flat(kinds, facts, context) if crit or not p.get("crit")]
        for r, g in self.rules("DamageDice", kinds, facts):
            count = self.build.value(r.get("diceNumber", 0), g, context)
            sides = re.sub(r"\D", "", str(self.build.filled(r.get("dieSize") or f"d{die}", g)))
            if r.get("critical") and not crit:
                continue
            if isinstance(count, (int, float)) and count >= 1 and sides:
                kind = self.build.filled(r.get("damageType") or w.type, g)
                dice.append({"n": int(count), "sides": int(sides), "type": kind if isinstance(kind, str) and "{" not in kind else w.type, "category": r.get("category", ""), "name": name_of(r, g), "crit": r.get("critical"), "slug": r.get("slug", "")})
        for rune in w.runes:
            if rune in RUNES:
                count, sides = RUNES[rune][0].split("d")
                dice.append({"n": int(count), "sides": int(sides), "type": RUNES[rune][1], "name": rune.capitalize()})
        if w.has("backstabber") and "target:condition:off-guard" in facts:
            flat.append({"name": "Backstabber", "type": "untyped", "value": 2 if w.potency >= 3 or self.level >= 16 else 1})
        kept = together([{**p, "type": p.get("type") if not p.get("kind") else f"{p['type']}/{p['kind']}"} if p.get("type") not in ("untyped", None) else p for p in flat])
        return dice, kept + [p for p in self.worse("str") if p["name"] == "Enfeebled" and ability] + self.boosts({"damage", "strike-damage"}, facts)

    def spell_numbers(self, casting=None) -> tuple[int, int]:
        """(attack bonus, difficulty) of their spells."""
        b = self.build
        ability = casting.attribute if casting else b.castings[0].attribute if b.castings else "cha" if b.sheet.class_id in ("champion", "bard") else "wis"
        rank = max(1, self.ranks.get(casting.rank if casting else "spellcasting", 0), self.ranks["class"] if not b.castings and b.sheet.class_id in ("champion", "monk") else 0)
        parts = [{"name": "", "value": self.attributes[ability]}, {"name": "", "value": self.prof(rank)}]
        attack = parts + self.flat({"spell-attack", "spell-attack-roll"}, set()) + self.worse("spell-attack") + self.boosts({"attack", "attack-roll", "spell-attack"})
        dc = parts + self.flat({"spell-dc"}, set()) + self.worse("dc") + self.boosts({"dc", "spell-dc"})
        return sum(p["value"] for p in together(attack)), 10 + sum(p["value"] for p in together(dc))

    def class_dc(self) -> int:
        return 10 + sum(p["value"] for p in together([{"name": "", "value": self.attributes[self.build.key]}, {"name": "", "value": self.prof(self.ranks["class"])}, *self.worse("dc")]))

    def shown(self, w: Weapon) -> str:
        dice, flat = self.harm(w, self.facts())
        out = "+".join(f"{d['n']}d{d['sides']}" for d in dice if d.get("category") != "persistent")
        extra = sum(p["value"] for p in flat)
        return out + (f"{extra:+d}" if extra else "")


def name_of(r: dict, g) -> str:
    name = r.get("name") or g.name
    return g.name if "{" in str(name) else str(name)


# --- things ---

LEVELS = {"greater striking": 2, "major striking": 3, "striking": 1}


def known(pack, item) -> tuple[str, dict | None, dict]:
    """(id, record, runes) of something someone owns. "+1 striking longsword" is a longsword with runes."""
    name = " ".join(item.name.casefold().split())
    runes: dict = {"property": []}
    if m := re.match(r"\+(\d) ", name):
        runes["potency"], name = min(3, int(m[1])), name[3:]
    for word, n in LEVELS.items():
        if name.startswith(word + " "):
            runes["striking"], name = n, name[len(word) + 1:]
            break
    while (first := name.split(" ")[0]) in RUNES and " " in name:
        runes["property"].append(first)
        name = name.partition(" ")[2]
    ref = getattr(item, "ref", "") or ""
    if ref not in pack.items or pack.items[ref]["kind"] not in ("weapon", "armor", "shield", "consumable", "ammo", "equipment", "backpack"):
        ref = ""
    for part in getattr(item, "magic", "").split(",") if ref else []:  # "potency:1,striking:1,flaming"
        k, _, n = part.strip().partition(":")
        if k in ("potency", "striking") and n.isdigit():
            runes[k] = max(runes.get(k, 0), int(n))
        elif k in RUNES:
            runes["property"].append(k)
    ref = ref or pack.item_names.get(name, "") or pack.own.get("things", {}).get(name, "") or pack.item_names.get(re.sub(r"s$", "", name), "")
    if not ref:
        last = name.split()[-1] if name else ""
        two = " ".join(name.split()[-2:])
        ref = next((r for r in (pack.item_names.get(two, ""), pack.item_names.get(last, ""), pack.own.get("things", {}).get(last, "")) if r and (pack.items[r].get("weapon") or pack.items[r].get("armor") or pack.items[r].get("shield"))), "")
    return ref, pack.items.get(ref), runes


# --- everyone else ---

AC = (14, 15, 15, 17, 18, 20, 21, 23, 24, 26, 27, 29, 30, 32, 33, 35, 36, 38, 39, 41, 42, 44, 45, 47, 48, 50)
ATTACK = (6, 6, 7, 9, 10, 12, 13, 15, 16, 18, 19, 21, 22, 24, 25, 27, 28, 30, 31, 33, 34, 36, 37, 39, 40, 42)
SAVE = (5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 18, 19, 21, 22, 23, 25, 26, 28, 29, 30, 32, 33, 35, 36, 37, 38)
HURT = ("1d4", "1d6+2", "1d6+3", "1d10+4", "1d10+6", "2d6+5", "2d6+7", "2d8+7", "2d8+9", "2d8+11", "2d8+13", "2d12+13", "2d12+15", "3d8+17", "3d10+17", "3d10+19", "3d10+21", "3d10+23", "3d10+25", "4d8+27", "4d8+29", "4d8+31", "4d10+33", "4d10+35", "4d12+37", "4d12+39")


def by_level(table: tuple, level: int):
    return table[max(0, min(len(table) - 1, level + 1))]


class Creature(Body):
    def __init__(self, id_: str, name: str, stats, pack, threat="", person=None, side="foes"):
        self.id, self.name, self.stats, self.pack, self.threat, self.person, self.side = id_, name, stats, pack, threat, person, side
        self.info: dict = pack.monsters.get(stats.monster, {}) if stats.monster else {}
        self.level = self.info.get("level", stats.level)
        self.traits = set(self.info.get("traits", [])) or {"humanoid"}
        self.casts = self.info.get("casts") or {}

    hp = property(lambda self: self.stats.hp, lambda self, v: setattr(self.stats, "hp", max(0, v)))
    max_hp = property(lambda self: self.stats.max_hp)
    temp = property(lambda self: self.stats.temp_hp, lambda self, v: setattr(self.stats, "temp_hp", v))
    effects = property(lambda self: self.stats.effects)

    def facts(self) -> set[str]:
        return {f"self:effect:{e['id']}" for e in self.effects} | {f"self:condition:{c}" for c in self.conditions}

    def base(self, name: str) -> int:
        for known in (name, name.capitalize()):  # set on the card by hand
            if known in self.stats.skills:
                return self.stats.skills[known]
        if name in SAVES:
            return self.info["saves"][name[:3]] if self.info else by_level(SAVE, self.level)
        if name == "perception":
            return self.info.get("perception", by_level(SAVE, self.level))
        if name in self.info.get("skills", {}):
            return self.info["skills"][name]
        ability = SKILLS.get(name, "int")
        return self.info["abilities"].get(ability, 0) if self.info else by_level(SAVE, self.level) - 2

    def stat(self, name: str, facts: set[str] = frozenset()) -> list[dict]:
        kind = name if name in SAVES or name == "perception" else SKILLS.get(name, "int")
        kinds = {name, "check", "saving-throw" if name in SAVES else "skill-check"}
        return [{"name": name.capitalize(), "value": self.base(name)}, *together(self.worse(kind) + self.boosts(kinds, facts))]

    def ac(self, facts: set[str] = frozenset()) -> int:
        return self.stats.defence + sum(p["value"] for p in together(self.worse("ac") + self.boosts({"ac"}, facts)))

    def better(self, selectors: set[str], outcome: str, facts: set[str]) -> str:
        return outcome

    def weapons(self) -> dict[str, Weapon]:
        out = {}
        for i, s in enumerate(self.info.get("strikes", [])):
            out[f"strike{i}"] = Weapon(f"strike{i}", s["name"].lower(), traits=s.get("traits", []), ranged=bool(s.get("ranged")), bonus=s["bonus"], damage=s["damage"], then=s.get("effects", []), text=s.get("text", ""), type=s["damage"][0][1] if s["damage"] else "bludgeoning")
        if not out and not self.stats.damage and (item := self.pack.items.get(self.stats.dice.get("wields", ""))):  # as the story tells it
            known, usual = item["weapon"], by_level(HURT, self.level)
            own = f"{known['dice']}{known['die']}+{max(0, self.level)}"  # someone dangerous hits at least as hard as before
            worth = lambda f: number(f, lambda p: 0, lambda n, s: n * (s + 1) / 2)  # noqa: E731
            out["strike0"] = Weapon("strike0", called(item["name"]), bonus=self.stats.attack, damage=[[max(own, usual, key=worth), known["type"]]], type=known["type"], ranged=bool(known.get("range")))
        elif not out:
            out["strike0"] = Weapon("strike0", "attack", bonus=self.stats.attack, damage=[[self.stats.damage or by_level(HURT, self.level), self.stats.damage_type]], type=self.stats.damage_type)
        elif self.stats.attack != max(s["bonus"] for s in self.info["strikes"]) and self.person:  # changed by hand on the card
            shift = self.stats.attack - max(s["bonus"] for s in self.info["strikes"])
            for w in out.values():
                w.bonus += shift
        return out

    def to_hit(self, w: Weapon, facts: set[str]) -> list[dict]:
        return [{"name": w.name.capitalize(), "value": w.bonus}, *together(self.worse("attack-dex" if w.ranged else "attack-str") + self.boosts(self.selectors_attack, facts))]

    selectors_attack = frozenset({"attack", "attack-roll", "strike-attack-roll", "check"})

    def spell_numbers(self, casting=None) -> tuple[int, int]:
        worse = sum(p["value"] for p in together(self.worse("dc")))
        return (self.casts.get("attack") or by_level(ATTACK, self.level)) + worse, (self.casts.get("dc") or by_level(SAVE, self.level) + 9) + worse

    def class_dc(self) -> int:
        return self.spell_numbers()[1]

    def resists(self, key: str = "Resistance") -> list[tuple[str, int]]:
        return [(r[0], r[1]) for r in self.info.get("resistances" if key == "Resistance" else "weaknesses", [])] + [(t, n) for e in self.effects for t, n in e.get("resist" if key == "Resistance" else "weak", [])]

    @property
    def immune(self) -> set[str]:
        return set(self.info.get("immunities", []))

    def immune_text(self, facts: set[str]) -> bool:
        """Immune to a kind of effect as a whole, such as anything mental."""
        return bool((self.immune | ({"mental"} if "mindless" in self.traits else set())) & (facts & {"mental", "emotion", "fear", "poison", "disease", "death", "sleep", "visual", "auditory", "fire", "cold", "electricity", "acid"}))


def bare(formula: str) -> str:
    return show(formula, lambda p: 0)
