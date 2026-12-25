"""Works out a Pathfinder character from what was chosen: attributes, proficiencies, feats, spells, and what is still open."""
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from .pack import Pack, load
from .values import holds, number

SHORT = {"str": "strength", "dex": "dexterity", "con": "constitution", "int": "intelligence", "wis": "wisdom", "cha": "charisma"}
SKILLS = {"acrobatics": "dex", "arcana": "int", "athletics": "str", "crafting": "int", "deception": "cha", "diplomacy": "cha", "intimidation": "cha", "medicine": "wis", "nature": "wis", "occultism": "int",
          "performance": "cha", "religion": "wis", "society": "int", "stealth": "dex", "survival": "wis", "thievery": "dex"}
SAVES = {"fortitude": "con", "reflex": "dex", "will": "wis"}
RANKS = ("untrained", "trained", "expert", "master", "legendary")
XP = [1000 * n for n in range(20)]
GROUPS = ("axe", "bomb", "bow", "brawling", "club", "crossbow", "dart", "firearm", "flail", "hammer", "knife", "pick", "polearm", "shield", "sling", "spear", "sword")
COMMON_TONGUES = ("draconic", "dwarven", "elven", "fey", "gnomish", "goblin", "halfling", "jotun", "orcish", "sakvroth", "chthonian", "diabolic", "empyrean", "necril", "aklo")

# How each class casts: (how, tradition or where it comes from, extra slots, spells in the book at level 1).
CASTERS = {
    "animist": ("prepared", "divine", 1), "bard": ("spontaneous", "occult", 2), "cleric": ("prepared", "divine", 2), "druid": ("prepared", "primal", 2), "magus": ("bounded", "arcane", 0), "necromancer": ("prepared", "occult", 1),
    "oracle": ("spontaneous", "divine", 3), "psychic": ("spontaneous", "occult", 1), "sorcerer": ("spontaneous", "", 3), "summoner": ("bounded", "", 0), "witch": ("prepared", "", 2), "wizard": ("prepared", "arcane", 2)}
BOOKS = {"wizard": (10, 5), "witch": (10, 5), "magus": (8, 4), "necromancer": (10, 5)}  # cantrips and 1st-rank spells to begin with; two more at each level
CANTRIPS = {"psychic": 3, "animist": 2}
ALSO = {"advanced-bloodline": 1, "greater-bloodline": 2, "advanced-revelation": 1, "greater-revelation": 2, "advanced-school-spell": 1}  # feats that give the next focus spell of a list


@dataclass
class Grant:
    """One feature, feat or action the character has, and where it came from."""

    id: str
    node: dict
    level: int
    path: str
    kind: str
    of: str = ""
    picks: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.node["name"]

    @property
    def text(self) -> str:
        return self.node.get("text", "")


@dataclass
class Casting:
    id: str
    name: str
    how: str  # prepared or spontaneous
    tradition: str
    attribute: str
    slots: list[int]  # by rank; [0] is unused
    cantrips: int
    book: tuple[int, int] | None = None
    gifts: dict[int, list[str]] = field(default_factory=dict)
    extra: dict[int, int] = field(default_factory=dict)  # slots only for gifts
    rank: str = "spellcasting"
    known: dict[int, list[str]] = field(default_factory=dict)  # repertoire, or what is prepared

    @property
    def top(self) -> int:
        return max((r for r in range(1, 11) if self.slots[r]), default=0)


def mod(value: float) -> int:
    return int(value) if value >= 0 else int(value)


def slots_for(how: str, base: int, level: int) -> list[int]:
    out = [0] * 11
    if how == "bounded":
        if level < 5:
            for rank, n in {1: ((1, 1),), 2: ((1, 2),), 3: ((1, 2), (2, 1)), 4: ((1, 2), (2, 2))}[level]:
                out[rank] = n
        else:
            top = min(9, (level + 1) // 2)
            out[top] = out[top - 1] = 2
        return out
    for rank in range(1, 10):
        if level >= 2 * rank - 1:
            out[rank] = base if level == 2 * rank - 1 else base + 1
    if level >= 19:
        out[10] = 1
    return out


class Build:
    def __init__(self, sheet, items: dict | None = None, pack: Pack | None = None):
        self.sheet, self.items, self.pack = sheet, items or {}, pack or load()
        self.level = sheet.level
        self.cls = self.pack.classes[sheet.class_id]
        self.ancestry = self.pack.ancestries[sheet.ancestry]
        self.background = self.pack.backgrounds.get(sheet.background) or {"name": (sheet.custom.get("background") or {}).get("name") or "Own background", "text": "", "boosts": [list(SHORT), list(SHORT)], **{
            "skills": [], "lore": [], "feats": [], **{k: v for k, v in (sheet.custom.get("background") or {}).items() if k in ("skills", "lore", "feats")}}}
        self.grants: list[Grant] = []
        self.needs: list[dict] = []
        self.flags: dict = {}
        self.ranks: dict[str, int] = dict.fromkeys(SKILLS, 0) | {"perception": self.cls["perception"], "class": 1, "spellcasting": 1 if self.cls["caster"] else 0}
        self.ranks |= {"fortitude": self.cls["saves"]["for"], "reflex": self.cls["saves"]["ref"], "will": self.cls["saves"]["wil"], **self.cls["attacks"], **self.cls["defenses"]}
        self.special: list[tuple[list, object]] = []  # weapons with a proficiency of their own: (definition, rank)
        self.mods: list[tuple[dict, Grant]] = []  # rules that count while playing
        self.numbers: dict[str, float] = {}  # odd single numbers, such as the difficulty of recovery
        self.languages: list[str] = [x for x in self.ancestry["languages"] if x != "common"]
        self.more_languages = self.more_skills = 0
        self.facts = {f"class:{sheet.class_id}", f"self:level:{self.level}", f"ancestry:{sheet.ancestry}", f"self:ancestry:{sheet.ancestry}", *(f"self:trait:{t}" for t in self.ancestry.get("traits", []))}
        self.suppressed: set[str] = set()
        self.at: dict[int, dict] = {}  # what was true at each level, for prerequisites
        self.boosts: list[tuple[int, str]] = []
        self.traits = set(self.ancestry.get("traits", [])) | {sheet.ancestry}
        self.castings: list[Casting] = []
        self._attributes()
        self._grow()
        self._cast()
        self._last()

    # --- attributes ---

    def _attributes(self) -> None:
        pick = self.pick
        everyone = [{"id": a, "name": n.capitalize()} for a, n in SHORT.items()]
        way = pick("ancestry.way", "How your ancestry shapes you", 1, [{"id": "usual", "name": "As usual"}, {"id": "free", "name": "Two of your choice", "text": "No fixed boosts and no flaw; an official option for any ancestry."}], self.ancestry["name"], optional=True)
        if way == ["free"]:
            self._boost(1, pick("ancestry.boosts", "Attributes your ancestry raises", 2, everyone, self.ancestry["name"]))
        else:
            fixed = [b[0] for b in self.ancestry["boosts"] if len(b) == 1]
            self._boost(1, fixed)
            free = sum(len(b) > 1 for b in self.ancestry["boosts"])
            if free:
                self._boost(1, pick("ancestry.boosts", "Attributes your ancestry raises", free, [e for e in everyone if e["id"] not in fixed], self.ancestry["name"]))
            for a in self.ancestry["flaws"]:
                self.boosts.append((1, f"-{a}"))
        first = [b for b in self.background["boosts"] if len(b) < 6]
        got = pick("background.boost", "Attribute your background raises", 1, [e for e in everyone if not first or e["id"] in first[0]], self.background["name"])
        self._boost(1, got)
        self._boost(1, pick("background.free", "One more attribute from your background", 1, lambda: [e for e in everyone if e["id"] not in got], self.background["name"]))
        keys = list(self.cls["key"])
        if self.sheet.class_id == "psychic":
            mind = self.pack.features.get((self.sheet.choices.get("class/subconscious-mind.subconsciousMind") or [""])[0].partition(":")[2], {})
            keys = mind.get("key") or ["int", "cha"]
        if self.sheet.class_id == "rogue":
            racket = self.pack.features.get((self.sheet.choices.get("class/rogues-racket.roguesRacket") or [""])[0].partition(":")[2], {})
            keys = list(dict.fromkeys([*(racket.get("key") or []), "dex"]))
        self.key = keys[0]
        if len(keys) > 1:
            self.key = (pick("class.key", "Key attribute", 1, [e for e in everyone if e["id"] in keys], self.cls["name"]) or keys)[0]
        self._boost(1, [self.key])
        for level in (1, 5, 10, 15, 20):
            if self.level >= level:
                self._boost(level, pick(f"boosts.{level}", "Four attributes to raise", 4, everyone, f"level {level}", level=level))
        self.attributes = self.attributes_at(self.level)
        for a, v in self.sheet.overrides.items():
            if a in SHORT:
                self.attributes[a] = int(v)

    def _boost(self, level: int, which: list[str]) -> None:
        self.boosts += [(level, a) for a in dict.fromkeys(which) if a in SHORT]

    def attributes_at(self, level: int) -> dict[str, int]:
        out = dict.fromkeys(SHORT, 0.0)
        for _, a in sorted((b for b in self.boosts if b[0] <= level), key=lambda b: (b[0], not b[1].startswith("-"))):
            if a.startswith("-"):
                out[a[1:]] -= 1
            else:
                out[a] += 1 if out[a] < 4 else 0.5
        return {a: mod(v) for a, v in out.items()}

    # --- choices ---

    def pick(self, key: str, name: str, count: int, options, of: str, *, level=1, twice=False, optional=False, kind="class", grant: Grant | None = None, change="", source="", free=False) -> list[str]:
        """Registers a choice and returns what was picked. `options` may be a function, asked only when someone looks."""
        picked = list(self.sheet.choices.get(key, []))[:max(0, count)]
        if count > 0:
            self.needs.append({"key": key, "name": name, "count": count, "picked": picked, "of": of, "level": level, "twice": twice, "change": change, "optional": optional, "options": options, "grant": grant, "kind": kind,
                               "source": source or key.split(".")[0], "free": free})
        return picked

    def options(self, need: dict) -> list[dict]:
        found = need["options"]() if callable(need["options"]) else need["options"]
        return [{"id": o["id"], "name": o["name"], "text": o.get("text", "")} | ({"rare": o["rare"]} if o.get("rare") else {}) for o in found]

    # --- growing up ---

    def _grow(self) -> None:
        a, of = self.ancestry, self.ancestry["name"]
        base = Grant(f"ancestry:{self.sheet.ancestry}", {**a, "text": ""}, 1, "ancestry", "ancestry", of)
        self._rules(base)
        for link in a["features"]:
            self.give(link, 1, f"ancestry/{link.partition(':')[2]}", "ancestry", of)
        heritage = self.pick("heritage", "Heritage", 1, lambda: [{"id": k, "name": h["name"], "text": h["text"], "rare": h.get("rarity", "")} for k, h in self.pack.heritages.items() if h["ancestry"] in (self.sheet.ancestry, "")], of, kind="ancestry")
        if heritage and (node := self.pack.heritages.get(heritage[0])):
            self.facts |= {f"heritage:{heritage[0]}", f"self:heritage:{heritage[0]}"}
            self.traits |= {heritage[0], *node.get("traits", [])}
            made = Grant(f"heritage:{heritage[0]}", node, 1, "heritage", "ancestry", of)
            self.grants.append(made)
            self._rules(made)
        b = self.background
        for s in b["skills"]:
            self.train(s, b["name"])
        if self.sheet.background == "custom":
            for s in self.pick("background.skills", "Trained skill from your background", 1, self.skill_options, b["name"]) if not b["skills"] else []:
                self.train(s, b["name"])
            if not b["feats"]:
                for f in self.pick("background.feat", "Skill feat from your background", 1, lambda: self.feat_options("skill", 1), b["name"]):
                    self.give(f, 1, "background/feat", "background", b["name"])
        for lore in b["lore"]:
            self.ranks[f"{lore.removesuffix(' Lore')} Lore"] = 1
        for link in b["feats"]:
            self.give(link, 1, f"background/{link.partition(':')[2]}", "background", b["name"])
        self._rules(Grant(f"background:{self.sheet.background}", {**b, "text": ""}, 1, "background", "background", b["name"]))
        cls = Grant(f"class:{self.sheet.class_id}", {**self.cls, "text": ""}, 1, "class", "class", self.cls["name"])
        for s in self.cls["skills"]:
            self.train(s, self.cls["name"])
        self._rules(cls)
        for level in range(1, self.level + 1):
            for at, link in self.cls["features"]:
                if at == level:
                    self.give(link, level, f"class/{link.partition(':')[2]}", "class", self.cls["name"])
            if level == 1:
                self._first_skills()
            if level in self.cls["feat_levels"]["increase"]:
                self._increase(level)
            self.at[level] = {"ranks": dict(self.ranks), "attributes": self.attributes_at(level), "names": {g.name.casefold() for g in self.grants}, "ids": {g.id for g in self.grants}}
            for kind in ("ancestry", "class", "general", "skill"):
                if level in self.cls["feat_levels"][kind]:
                    self._feat(kind, level)
        if self.sheet.class_id == "animist":
            for link in self.pick("apparitions", "Apparitions you are bound to", 2 + (self.level >= 7) + (self.level >= 15), lambda: [option(i, self.pack.get(i)) for i in self.pack.tagged["animist-apparition"]], self.cls["name"], change="long"):
                self.give(link, 1, f"apparitions/{link.partition(':')[2]}", "class", self.cls["name"])
        for key in ("feats", "features"):
            for id_ in self.sheet.overrides.get(key, []):
                self.give(f"{key[:-1]}:{id_}", self.level, f"own/{id_}", "own", "added by hand")
        for s in self.sheet.overrides.get("skills", []):
            self.ranks[s.casefold()] = max(1, self.ranks.get(s.casefold(), 0))

    def train(self, skill: str, of: str, rank: int = 1) -> None:
        skill = skill.casefold() if skill.casefold() in SKILLS else skill
        if rank == 1 and self.ranks.get(skill, 0) >= 1:
            self.more_skills += 1  # already trained: another skill instead
        self.ranks[skill] = max(self.ranks.get(skill, 0), rank)

    def skill_options(self) -> list[dict]:
        return [{"id": s, "name": s.capitalize(), "text": f"{SHORT[a].capitalize()} {self.attributes[a]:+d}"} for s, a in SKILLS.items()]

    def _first_skills(self) -> None:
        fixed = {s for s in SKILLS if self.ranks[s]}
        count = self.cls["more_skills"] + max(0, self.attributes["int"]) + self.more_skills
        for s in self.pick("class.skills", "Trained skills", min(count, len(SKILLS) - len(fixed)), lambda: [o for o in self.skill_options() if o["id"] not in fixed], self.cls["name"]):
            self.ranks[s] = max(1, self.ranks.get(s, 0))

    def _increase(self, level: int) -> None:
        before = dict(self.ranks)
        most = 4 if level >= 15 else 3 if level >= 7 else 2
        got = self.pick(f"increase.{level}", "Skill to get better at", 1,
                        lambda: [{"id": s, "name": s.capitalize() if s in SKILLS else s, "text": f"From {RANKS[r]} to {RANKS[r + 1]}"} for s, r in before.items() if (s in SKILLS or s.endswith("Lore")) and r < most], f"level {level}", level=level)
        for s in got:
            if s in self.ranks:
                self.ranks[s] = min(4, self.ranks[s] + 1)

    def _feat(self, kind: str, level: int) -> None:
        names = {"ancestry": "Ancestry feat", "class": f"{self.cls['name']} feat", "general": "General feat", "skill": "Skill feat"}
        key = f"feat.{kind}.{level}"
        for id_ in self.pick(key, names[kind], 1, lambda: self.feat_options(kind, level, key), f"level {level}", level=level, kind="feat"):
            self.give(id_, level, f"{key}/{id_.partition(':')[2]}", "feat", names[kind])

    # --- feats and what they need ---

    def feat_options(self, kind: str, level: int, key: str = "", everything=False) -> list[dict]:
        mine = {g.id for g in self.grants if not g.path.startswith(f"{key}/")}
        out = []
        for id_, f in self.pack.feats.items():
            if f["level"] > level or f["category"] not in {"general": ("general", "skill")}.get(kind, (kind,)):
                continue
            traits = f.get("traits", [])
            if not everything:
                other = "archetype" in traits
                if kind == "class" and not (self.sheet.class_id in traits or (other and self.sheet.archetypes)) or kind == "ancestry" and not self.traits & set(traits) or kind in ("skill", "general") and other and not self.sheet.archetypes:
                    continue
                if f"feat:{id_}" in mine and not f.get("repeat"):
                    continue
                if self.lacking(f, level):
                    continue
            out.append(option(f"feat:{id_}", f))
        return sorted(out, key=lambda o: (-self.pack.feats[o["id"][5:]]["level"], o["name"]))

    def lacking(self, feat: dict, level: int) -> str:
        """The first prerequisite that isn't met."""
        state = self.at.get(level) or {"ranks": self.ranks, "attributes": self.attributes, "names": {g.name.casefold() for g in self.grants}, "ids": {g.id for g in self.grants}}
        return next((n for n in feat.get("needs", []) if self._meets(n, state) is False), "")

    def _meets(self, need: str, state: dict) -> bool | None:
        low = need.casefold().strip(" .")
        ranks = state["ranks"]
        if m := re.match(r"(trained|expert|master|legendary) in (.+)", low):
            want, rest = RANKS.index(m[1]), m[2]
            if "at least one" in rest or "any skill" in rest or "one or more" in rest:
                return any(r >= want for s, r in ranks.items() if s in SKILLS)
            parts = [p for p in re.split(r",? or |, (?:and )?| and |/", rest) if p]
            found = []
            for p in parts:
                key = p.strip().removesuffix(" saves").removesuffix(" saving throws").strip()
                if key in ranks:
                    found.append(ranks[key] >= want)
                elif "lore" in key:
                    found.append(any(r >= want for s, r in ranks.items() if s.endswith("Lore")))
                elif key.endswith("armor"):
                    found.append(ranks.get(key.split()[0], 0) >= want)
            return (all(found) if " and " in rest and " or " not in rest else any(found)) if found else None
        if found := re.findall(r"(strength|dexterity|constitution|intelligence|wisdom|charisma) \+(\d)", low):
            short = {n: a for a, n in SHORT.items()}
            met = [state["attributes"][short[n]] >= int(v) for n, v in found]
            return any(met) if " or " in low else all(met)
        if "focus pool" in low or "focus spell" in low:
            return bool(self.cls["caster"] or any(self.pack.get(i) and self.pack.get(i).get("focus") for i in state["ids"]))
        if "spellcasting class feature" in low or "ability to cast" in low or "spell slots" in low:
            return self.cls["caster"]
        clean = lambda t: re.sub(r" (class feature|feature|doctrine|muse|order|instinct|racket|style|mystery|bloodline|cause|methodology|way|eidolon|innovation|research field|patron|school|feat|tenet)$", "", t.strip())  # noqa: E731
        parts = [clean(p) for p in re.split(r",? or |, |;", low)]
        names = {clean(n) for n in state["names"]} | {n.partition(": ")[2] for n in state["names"] if ": " in n} | state["names"]
        if any(p in names or p.replace("way of the ", "") in names for p in parts):
            return True
        return False if any(p in self.known_names for p in parts) else None

    @property
    def known_names(self) -> set[str]:
        if not hasattr(self.pack, "_names"):
            self.pack.__dict__["_names"] = {n["name"].casefold() for g in (self.pack.feats, self.pack.features) for n in g.values()} | {re.sub(r" (instinct|muse|order|racket|eidolon)$", "", n["name"].casefold()) for n in self.pack.features.values()}
        return self.pack._names

    # --- receiving something, and its rules ---

    def give(self, link: str, level: int, path: str, kind: str, of: str, preset: dict | None = None) -> None:
        node = self.pack.get(link)
        if not node or link in self.suppressed or len(path) > 400:
            return
        if any(g.id == link for g in self.grants) and not node.get("repeat"):
            return
        g = Grant(link, node, level, path, kind, of)
        g.picks |= preset or {}
        self.grants.append(g)
        what, id_ = link.split(":", 1)
        self.facts |= {f"{what}:{id_}", *([f"feature:{id_}"] if what == "feat" and kind == "class" else [])}
        for link_ in node.get("suppress", []):
            self.suppressed.add(link_)
            self.grants = [x for x in self.grants if x.id != link_]
        for name, rank in node.get("prof", {}).items():
            name = "class" if name in self.pack.classes and name == self.sheet.class_id else name
            if name not in self.pack.classes:
                self.ranks[name] = max(self.ranks.get(name, 0), rank)
        if langs := node.get("languages"):
            self.languages += [x for x in langs["granted"] if x not in self.languages]
            self.more_languages += langs["slots"]
        self._rules(g)

    def filled(self, x, g: Grant):
        """The text of a rule with the choices put in: "{instinct}", "{energy.type}", "{actor|flags.system.x}"."""
        if isinstance(x, str) and "{" in x:
            if (m := re.fullmatch(r"\{([^{}]+)\}", x)) and (whole := self._named(m[1], g)) is not None:
                return whole
            return re.sub(r"\{([^{}]+)\}", lambda m: str(v if (v := self._named(m[1], g)) is not None else m[0]), x)
        if isinstance(x, list):
            return [self.filled(y, g) for y in x]
        if isinstance(x, dict):
            return {k: self.filled(v, g) for k, v in x.items()}
        return x

    def _named(self, name: str, g: Grant):
        name = name.removeprefix("item|flags.system.rulesSelections.")
        if name.startswith("actor|"):
            path = name[6:]
            if path == "class.slug":
                return self.sheet.class_id
            return self.look(path, g)
        if name in ("item|id", "item|_id"):
            return "own"
        first, *rest = name.split(".")
        found = g.picks.get(first)
        for r in rest:
            found = found.get(r) if isinstance(found, dict) else None
        return found

    def look(self, path: str, g: Grant | None = None, more: dict | None = None):
        """What an @path in a value stands for."""
        path = path.removeprefix("actor.")
        path = path.replace("flags.pf2e.", "flags.system.")
        if more and path in more:
            return more[path]
        if path == "level" or path == "system.details.level.value":
            return self.level
        if path == "item.level":
            return g.level if g else self.level
        if m := re.match(r"(?:system\.)?abilities\.(\w+)\.mod", path):
            return self.attributes.get(m[1], 0)
        if m := re.match(r"system\.skills\.([\w-]+)\.rank", path):
            return self.ranks.get(m[1], 0)
        if m := re.match(r"system\.(?:proficiencies\.(?:defenses|attacks)|saves)\.([\w-]+)(?:\.rank)?$", path):
            return self.ranks.get(m[1], 0)
        if m := re.match(r"item\.flags\.system\.rulesSelections\.([\w.]+)", path):
            return self._named(m[1], g) if g else None
        if path.startswith("flags.system."):
            at = self.flags
            for part in path[13:].split("."):
                at = at.get(part) if isinstance(at, dict) else None
            return at
        return 0

    def value(self, formula, g: Grant | None = None, more: dict | None = None):
        if isinstance(formula, str):
            formula = self.filled(formula, g) if g else formula
        try:
            return number(formula, lambda p: self.look(p, g, more))
        except (ValueError, TypeError, IndexError):
            return 0

    def _rules(self, g: Grant) -> None:
        for r in g.node.get("rules", []):
            if "predicate" in r and r["key"] in ("ChoiceSet", "GrantItem", "ActiveEffectLike", "RollOption") and not holds(self.filled(r["predicate"], g), self.facts):
                continue
            match r["key"]:
                case "ChoiceSet":
                    self._choose(r, g)
                case "GrantItem":
                    link = self.filled(r.get("uuid", ""), g)
                    if isinstance(link, str) and ":" in link and "{" not in link:
                        id_ = link.partition(":")[2]
                        self.give(link, g.level, f"{g.path}/{id_}", g.kind, g.name, {k: self.filled(v, g) for k, v in (r.get("preselectChoices") or {}).items()})
                case "ActiveEffectLike":
                    self._set(str(self.filled(r["path"], g)), r.get("mode"), self.filled(r.get("value"), g), g)
                case "RollOption":
                    option_ = str(self.filled(r.get("option", ""), g))
                    if not r.get("toggleable") and r.get("domain") in (None, "all"):
                        value = self.filled(r.get("value", True), g)
                        if isinstance(value, str) and value not in ("true", ""):
                            value = self.value(value, g)
                        if value:
                            self.facts.add(option_ if value is True else f"{option_}:{int(value) if isinstance(value, float) else value}")
                    elif r.get("toggleable"):
                        self.mods.append((r, g))
                case "MartialProficiency":
                    self.special.append((self.filled(r.get("definition", []), g), r.get("sameAs") or self.filled(r.get("value", 1), g)))
                case "Sense" | "CreatureSize" | "ItemAlteration" if r["key"] != "Sense":
                    pass
                case _:
                    self.mods.append((r, g))

    def _set(self, path: str, how: str, value, g: Grant) -> None:
        if m := re.fullmatch(r"system\.skills\.([\w-]+)(\.rank)?", path):
            name = m[1] if m[1] in SKILLS else " ".join(w.capitalize() for w in m[1].split("-"))
            rank = int(self.value(value.get("rank", 1) if isinstance(value, dict) else value, g))
            if g.level == 1 and rank == 1 and name in SKILLS:
                self.train(name, g.name)
            else:
                self.ranks[name] = max(self.ranks.get(name, 0), rank)
        elif m := re.fullmatch(r"system\.(?:proficiencies\.(?:defenses|attacks)|saves|proficiencies)\.([\w-]+)\.rank", path):
            self.ranks[m[1]] = max(self.ranks.get(m[1], 0), int(self.value(value, g)))
        elif path in ("system.perception.rank", "system.attributes.perception.rank"):
            self.ranks["perception"] = max(self.ranks["perception"], int(self.value(value, g)))
        elif path == "system.build.languages.granted":
            self.languages += [x for x in ([value] if isinstance(value, str) else value.get("slug", []) if isinstance(value, dict) else value or []) if isinstance(x, str) and x not in self.languages]
        elif path == "system.build.languages.max":
            self.more_languages += int(self.value(value, g))
        elif path.startswith("flags.system."):
            at = self.flags
            *way, last = path[13:].split(".")
            for part in way:
                at = at.setdefault(part, {}) if isinstance(at, dict) else {}
            if not isinstance(at, dict):
                return
            if isinstance(value, str) and re.search(r"[@(]|^\d", value):
                value = self.value(value, g)
            old = at.get(last)
            if how == "add" and isinstance(old, list):
                at[last] = [*old, value]
            elif how == "add":
                at[last] = [value] if isinstance(value, dict) else (old or 0) + value if isinstance(value, (int, float)) and isinstance(old or 0, (int, float)) else value
            elif how == "upgrade" and isinstance(old, (int, float)) and isinstance(value, (int, float)):
                at[last] = max(old, value)
            else:
                at[last] = value
        else:
            amount = self.value(value, g)
            if isinstance(amount, (int, float)):
                old = self.numbers.get(path)
                self.numbers[path] = amount if old is None and how not in ("subtract",) else {"add": lambda: old + amount, "subtract": lambda: (old or 0) - amount, "upgrade": lambda: max(old, amount), "downgrade": lambda: min(old, amount)}.get(how, lambda: amount)()
            elif isinstance(value, str):
                self.flags[path] = value

    # --- choices inside rules ---

    def _choose(self, r: dict, g: Grant) -> None:
        flag = r["flag"]
        if flag in g.picks:
            if r.get("rollOption"):
                self.facts.add(f"{r['rollOption']}:{g.picks[flag]}")
            return
        spec = self.filled(r.get("choices"), g)
        offers = list(self._offers(spec, g))
        if isinstance(spec, dict) and (spec.get("ownedItems") or spec.get("itemType") == "deity") or not offers:
            return
        key = f"{g.path}.{flag}"
        name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", flag).replace("_", " ").replace("-", " ").strip()
        name = g.name if name.casefold() in g.name.casefold() or g.name.casefold() in name.casefold() else f"{g.name}: {name.lower()}"
        picked = self.pick(key, name, 1, offers, g.of, level=g.level, kind=g.kind, grant=g)
        if picked and (offer := next((o for o in offers if o["id"] == picked[0]), None)):
            g.picks[flag] = offer["value"]
            slug = offer["value"].get("slug", offer["id"]) if isinstance(offer["value"], dict) else str(offer["value"]).partition(":")[2] or offer["value"]
            self.facts |= {f"{r.get('rollOption') or g.id.partition(':')[2]}:{slug}"}

    def _offers(self, spec, g: Grant) -> Iterator[dict]:
        if isinstance(spec, list):
            for c in spec:
                if not isinstance(c, dict) or "predicate" in c and not holds([p for p in aslist(c["predicate"]) if "deity:" not in str(p)], self.facts):
                    continue
                v = c.get("value")
                node = self.pack.get(v) if isinstance(v, str) else None
                name = c["name"] if c.get("name") and not c["name"].startswith("{") else node["name"] if node else str(v)
                yield {"id": v if isinstance(v, str) else slug(name), "name": name, "text": node["text"] if node else "", "value": v}
        elif isinstance(spec, str):
            if spec == "weaponGroups":
                yield from ({"id": x, "name": x.capitalize(), "value": x} for x in GROUPS if x != "shield")
                return
            found = self.look(spec.removeprefix("actor|").removeprefix("actor."), g) if spec.startswith("flags") else None
            for c in found if isinstance(found, list) else [{"value": k, **(v if isinstance(v, dict) else {"label": v})} for k, v in found.items()] if isinstance(found, dict) else []:
                v = c.get("value", c) if isinstance(c, dict) else c
                node = self.pack.get(v) if isinstance(v, str) else None
                if isinstance(v, str):
                    yield {"id": v, "name": node["name"] if node else str(v).partition(":")[2].replace("-", " ").capitalize() or str(v), "text": node["text"] if node else "", "value": v}
        elif isinstance(spec, dict) and "config" in spec:
            lists = {"skills": SKILLS, "weaponGroups": GROUPS, "saves": SAVES, "baseWeaponTypes": [k for k, i in self.pack.items.items() if i["kind"] == "weapon" and i.get("base") == k and not i.get("rarity")]}
            for x in lists.get(spec["config"], []):
                yield {"id": x, "name": x.replace("-", " ").capitalize(), "value": x}
        elif isinstance(spec, dict) and "filter" in spec:
            for link, node in self._candidates(spec):
                value = link.partition(":")[2] if spec.get("slugsAsValues") else link
                yield {**option(link, node), "id": value if spec.get("slugsAsValues") else link, "value": value}

    def _candidates(self, spec: dict):
        rule, kind = spec["filter"], spec.get("itemType") or "feat"
        if kind == "deity":
            return []
        cache = self.pack.__dict__.setdefault("_found", {})
        key = json.dumps([rule, kind, sorted(f for f in self.facts if f in json.dumps(rule))], sort_keys=True)
        if key in cache:
            return cache[key]
        tags = [r[9:] for r in aslist(rule) if isinstance(r, str) and r.startswith("item:tag:")]
        out = []
        if kind == "feat" and tags:
            pool = [(i, self.pack.get(i)) for i in self.pack.tagged.get(tags[0], [])]
        elif kind == "feat":
            pool = [(f"feat:{k}", n) for k, n in self.pack.feats.items()]
        elif kind in ("action", "spell", "heritage", "ancestry"):
            pool = [(f"{kind}:{k}", n) for k, n in getattr(self.pack, {"ancestry": "ancestries"}.get(kind, kind + "s")).items()]
        else:
            pool = [(f"item:{k}", n) for k, n in self.pack.items.items() if n["kind"] == kind]
        for link, node in pool:
            if holds(rule, self.facts | node_facts(link, node)):
                out.append((link, node))
        cache[key] = sorted(out, key=lambda x: x[1]["name"])
        return cache[key]

    # --- spells ---

    def _cast(self) -> None:
        id_ = self.sheet.class_id
        if id_ in CASTERS:
            how, tradition, base = CASTERS[id_]
            tradition = tradition or self._tradition(id_)
            c = Casting(id_, self.cls["name"], "prepared" if how == "bounded" and id_ == "magus" else "spontaneous" if how == "bounded" else how, tradition, self.key if id_ != "magus" else "int", slots_for(how, base, self.level), CANTRIPS.get(id_, 5),
                        BOOKS.get(id_))
            for g in self.grants:
                gifts = dict(g.node.get("gifts", {}))
                for s in g.node.get("focus", []) if g.kind == "class" else []:  # some features give an ordinary spell this way
                    if s in self.pack.spells and not self.pack.spells[s]["focus"] and "cantrip" not in self.pack.spells[s]["traits"]:
                        gifts[str(self.pack.spells[s]["rank"])] = [*gifts.get(str(self.pack.spells[s]["rank"]), []), s]
                if psi := self.pack.own.get("psi", {}).get(g.id[8:]):
                    gifts["0"] = psi
                for rank, spells in gifts.items():
                    if rank == "0" and spells and "cantrip" not in self.pack.spells.get(spells[0], {}).get("traits", ["cantrip"]):
                        rank = self.pack.spells[spells[0]]["rank"]
                    if "animist-apparition" in g.node.get("tags", []):
                        continue
                    if id_ not in ("magus",) and int(rank) <= max(c.top, 1):
                        if (dragon := next((v for v in g.picks.values() if isinstance(v, dict)), None)) and len(spells) > 1 and id_ == "sorcerer":
                            order = {"arcane": 0, "divine": 1, "occult": 2, "primal": 3}.get(dragon.get("tradition"), 0) if g.id.endswith("draconic") else 0
                            spells = [spells[min(order, len(spells) - 1)]]
                        elif id_ == "sorcerer":
                            spells = spells[:1]
                        c.gifts.setdefault(int(rank), []).extend(s for s in spells if s in self.pack.spells and s not in c.gifts.get(int(rank), []))
            if id_ == "wizard" and c.gifts:
                c.extra = {r: 1 for r in range(0, c.top + 1) if c.gifts.get(r)}
            if id_ == "sorcerer":  # the bloodline fills one of the known spells of each rank
                c.extra = {}
            self._learn(c)
            if id_ == "animist":  # the spirits they are bound to lend spells of their own
                spirits = Casting("spirits", "Apparitions", "spontaneous", "divine", "wis", slots_for("prepared", 1, self.level), 0)
                spirits.slots = [0, *(min(1, n) for n in spirits.slots[1:10]), 0]
                for g in self.grants:
                    if "animist-apparition" in g.node.get("tags", []):
                        for rank, spells in g.node["gifts"].items():
                            if int(rank) <= spirits.top:
                                spirits.known.setdefault(int(rank), []).extend(s for s in spells if s in self.pack.spells)
                self.castings.append(spirits)
        for other in CASTERS:  # another class's magic, by its archetype feats
            if other == id_ or f"feat:{other}-dedication" not in self.facts:
                continue
            how, tradition, _ = CASTERS[other]
            slots = [0] * 11
            for name, steps in (("basic", ((1, 4), (2, 6), (3, 8))), ("expert", ((4, 12), (5, 14), (6, 16))), ("master", ((7, 18), (8, 20)))):
                if any(f"feat:{name}-{other}-{word}" in self.facts for word in ("spellcasting", "bloodline-spellcasting", "psychic-spellcasting")):
                    for rank, level in steps:
                        slots[rank] = int(self.level >= level)
            attribute = (self.pack.classes[other]["key"] or ["int"])[0]
            c = Casting(other, f"{self.pack.classes[other]['name']} archetype", "spontaneous" if how == "spontaneous" or other == "summoner" else "prepared", tradition or self._tradition(other) or "arcane", "int" if other == "magus" else attribute, slots, 2, rank=f"cast:{other}")
            self.ranks[c.rank] = 3 if any(slots[7:]) else 2 if any(slots[4:]) else 1
            self._learn(c)
        self._focus()

    def _tradition(self, id_: str) -> str:
        for g in self.grants:
            for v in g.picks.values():
                if isinstance(v, dict) and v.get("tradition"):
                    return v["tradition"]
            if g.node.get("tradition"):
                return g.node["tradition"]
        return self.flags.get(f"system.proficiencies.aliases.{id_}") or (self.flags.get("eidolon") or {}).get("tradition") or "arcane"

    def spell_options(self, tradition: str, rank: int, exact=False) -> list[dict]:
        out = []
        for id_, s in self.pack.spells.items():
            cantrip = "cantrip" in s["traits"]
            if tradition in s["traditions"] and not s["focus"] and not s.get("ritual") and (cantrip if rank == 0 else not cantrip and (s["rank"] == rank if exact else s["rank"] <= rank)):
                out.append(spell_option(id_, s))
        return sorted(out, key=lambda o: (-self.pack.spells[o["id"]]["rank"], o["name"]))

    def _learn(self, c: Casting) -> None:
        say = lambda r: "Cantrips" if not r else f"Rank {r} spells"  # noqa: E731
        ranks = [r for r in range(1, c.top + 1) if c.slots[r]]
        level = lambda r: 1 if c.rank != "spellcasting" else max(1, 2 * r - 1)  # noqa: E731
        gifts = lambda r: list(c.gifts.get(r, []))  # noqa: E731
        spells = lambda t, r: (lambda: self.spell_options(t, r))  # noqa: E731
        if c.book:
            first, start = c.book
            known = {0: [*self.pick(f"book.{c.id}.0", "Cantrips you know", first, spells(c.tradition, 0), c.name, kind="spells", source="book"), *gifts(0)]}
            known[1] = [*self.pick(f"book.{c.id}.1", "Rank 1 spells you know", start, lambda: self.spell_options(c.tradition, 1, True), c.name, kind="spells", source="book"), *gifts(1)]
            for lv in range(2, self.level + 1):
                rank = max(r for r in range(1, 11) if slots_for("bounded" if c.id == "magus" else "prepared", 2, lv)[r])
                got = self.pick(f"book.{c.id}.level{lv}", "Two spells you learned", 2, spells(c.tradition, rank), c.name, level=lv, kind="spells", source="book")
                for s in got:
                    if s in self.pack.spells:
                        known.setdefault(self.pack.spells[s]["rank"], []).append(s)
            for r in range(2, c.top + 1):
                known.setdefault(r, []).extend(gifts(r))
            pool = lambda r: [spell_option(s, self.pack.spells[s]) for k in (known if r else [0]) if (k == 0) == (r == 0) and k <= r for s in dict.fromkeys(known.get(k, [])) if s in self.pack.spells]  # noqa: E731
        else:
            pool = lambda r: self.spell_options(c.tradition, r) + [spell_option(s, self.pack.spells[s]) for k in range(1 if r else 0, r + 1) for s in c.gifts.get(k, []) if c.tradition not in self.pack.spells[s]["traditions"]]  # noqa: E731
        if c.how == "prepared":
            c.known[0] = self.pick(f"spells.{c.id}.0", "Cantrips prepared", c.cantrips + (1 if c.extra.get(0) else 0), lambda: pool(0), c.name, kind="spells", change="long", source="spells")
            for r in ranks:
                n = c.slots[r] + c.extra.get(r, 0)
                c.slots[r] = n
                c.known[r] = self.pick(f"spells.{c.id}.{r}", f"{say(r)} prepared", n, lambda r=r: pool(r), c.name, level=level(r), twice=True, kind="spells", change="long", source="spells")
        else:
            given = 1 if c.id == "sorcerer" else 0
            c.known[0] = [*self.pick(f"spells.{c.id}.0", "Cantrips", c.cantrips - given, lambda: [o for o in pool(0) if o["id"] not in gifts(0)], c.name, kind="spells", change="level", source="spells"), *gifts(0)]
            for r in ranks:
                n = max(2 if c.id == "summoner" else 1, c.slots[r] - (given if gifts(r) else 0))
                c.known[r] = [*self.pick(f"spells.{c.id}.{r}", say(r), n, lambda r=r: [o for o in pool(r) if o["id"] not in gifts(r)], c.name, level=level(r), kind="spells", change="level", source="spells"), *gifts(r)]
            if self.level >= 3 and c.rank == "spellcasting" and ranks:
                mine = lambda: [spell_option(s, self.pack.spells[s]) for s in dict.fromkeys(s for r in ranks for s in c.known[r]) if s in self.pack.spells]  # noqa: E731
                self.signature = set(self.pick(f"signature.{c.id}", "Signature spells", min(len(ranks), len(mine())), mine, c.name, level=3, kind="spells", change="level", source="signature"))
        c.known = {r: [s for s in v if s in self.pack.spells] for r, v in c.known.items()}
        for s in self.sheet.overrides.get("spells", []):
            if s in self.pack.spells and c.rank == "spellcasting":
                c.known.setdefault(0 if "cantrip" in self.pack.spells[s]["traits"] else self.pack.spells[s]["rank"], []).append(s)
        self.castings.append(c)

    signature: set[str] = frozenset()

    def _focus(self) -> None:
        """Focus spells, which cost a focus point, and the cantrips that come with them."""
        found: list[str] = []
        owned = {g.id.partition(":")[2] for g in self.grants}
        main_ = self.sheet.class_id
        for g in self.grants:
            spells = [s for s in g.node.get("focus", []) if self.pack.spells.get(s, {}).get("focus")]
            if not spells or g.id == "feature:witch-lessons":
                continue
            if g.kind == "class" and len(spells) > 1 and any(t in g.node.get("tags", []) for t in ("sorcerer-bloodline", "oracle-mystery", "wizard-arcane-school")):
                spells = [s for i, s in enumerate(spells) if i == 0 or any(ALSO[f] == i for f in owned & set(ALSO))]
            elif len(spells) > 1 and (g.id in ("feature:devotion-spells", "feature:hex-spells") or g.id.startswith("feat:") and re.search(r"initiate|advanced|masterful|peerless|qi-spells", g.id)):
                spells = self.pick(f"{g.path}.focus", f"{g.name}: spell", 1, [spell_option(s, self.pack.spells[s]) for s in spells], g.of, level=g.level, kind="spells", source="focus", grant=g)
            found += spells
        for feat, rank in (("domain-initiate", 1), ("advanced-domain", 4), ("deitys-domain", 1), ("advanced-deitys-domain", 4), ("deity-s-domain", 1)):
            for g in self.grants:
                if g.id == f"feat:{feat}":
                    found += self.pick(f"{g.path}.focus", f"{g.name}: spell", 1, [spell_option(k, s) for k, s in self.pack.spells.items() if s["focus"] and "cleric" in s["traits"] and s["rank"] == rank], g.of, level=g.level, kind="spells", source="focus", grant=g)
        found += self.pack.own.get("class_spells", {}).get(main_, [])
        for g in self.grants:
            found += self.pack.own.get("feature_spells", {}).get(g.id.partition(":")[2], [])
        self.focus = [s for s in dict.fromkeys(found) if s in self.pack.spells]
        self.focus_points = min(3, sum("cantrip" not in self.pack.spells[s]["traits"] for s in self.focus))
        if main_ == "psychic":
            self.focus_points = max(2, self.focus_points)

    # --- finishing ---

    def _last(self) -> None:
        count = max(0, self.attributes["int"]) + self.more_languages
        known = list(self.languages)
        pool = list(dict.fromkeys([*(self.ancestry["more_languages"].get("value") or []), *COMMON_TONGUES]))
        self.languages += self.pick("languages", "Languages", min(count, len([p for p in pool if p not in known])), [{"id": x, "name": x.replace("-", " ").capitalize()} for x in pool if x not in known], self.ancestry["name"])
        self.senses = ([self.ancestry["vision"]] if self.ancestry["vision"] != "normal" else []) + [s for g in self.grants for s in g.node.get("senses", [])]
        self.senses += [str(r.get("selector")) for r, _ in self.mods if r["key"] == "Sense"]
        self.senses = [s.replace("-", " ") for s in dict.fromkeys(self.senses)]
        if "darkvision" in self.senses:
            self.senses = [s for s in self.senses if s != "low light vision"]
        self.facts |= {f"skill:{s}:rank:{r}" for s, r in self.ranks.items()}
        self.features = [g for g in self.grants if g.text]

    def problems(self) -> list[dict]:
        out = []
        for n in self.needs:
            if len(n["picked"]) < n["count"]:
                if not n["optional"]:
                    out.append({"key": n["key"], "text": f"{n['name']} ({n['of']})", "missing": True})
                continue
            if not n["twice"] and len(set(n["picked"])) < len(n["picked"]):
                out.append({"key": n["key"], "text": f"{n['name']}: the same one twice"})
            ids = {o["id"] for o in self.options(n)}
            for p in n["picked"]:
                if p not in ids:
                    node = self.pack.get(p) or self.pack.spells.get(p) or {"name": p}
                    lacks = self.lacking(node, n["level"]) if n["key"].startswith("feat.") and "category" in node else ""
                    out.append({"key": n["key"], "text": f"{n['name']}: {node['name']} can't be chosen here" + (f"; it needs {lacks[0].lower() + lacks[1:]}" if lacks else "")})
        return out


def aslist(x) -> list:
    return x if isinstance(x, list) else [x]


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


def option(id_: str, node: dict) -> dict:
    needs = f"Needs {'; '.join(node['needs'])}. " if node.get("needs") else ""
    level = f"Level {node['level']}. " if node.get("level", 1) > 1 and id_.startswith("feat:") else ""
    return {"id": id_, "name": node["name"], "text": f"{level}{needs}{node.get('text', '')}", "rare": node.get("rarity", "")}


def spell_option(id_: str, s: dict) -> dict:
    cantrip = "cantrip" in s["traits"]
    facts = [("Cantrip" if cantrip else f"{'Focus spell, rank' if s['focus'] else 'Rank'} {s['rank']}"), f"{s['time']} action{'s' if s['time'] != '1' else ''}" if s["time"][:1].isdigit() and len(s["time"]) < 7 else s["time"], s["range"], s["duration"]]
    return {"id": id_, "name": s["name"], "text": f"{', '.join(x for x in facts if x)}. {s['text']}", "rare": s.get("rarity", "")}


def node_facts(link: str, node: dict) -> set[str]:
    """What the rules can ask about a feat, spell or thing."""
    id_ = link.partition(":")[2]
    out = {f"item:slug:{id_}", f"item:level:{node.get('level', node.get('rank', 0))}", f"item:rarity:{node.get('rarity', 'common')}", f"item:type:{node.get('kind', link.partition(':')[0])}", *(f"item:trait:{t}" for t in node.get("traits", [])),
           *(f"item:tag:{t}" for t in node.get("tags", [])), *(f"item:tradition:{t}" for t in node.get("traditions", []))}
    if node.get("category"):
        out.add(f"item:category:{node['category']}")
    if "magical" in node.get("traits", []):
        out.add("item:magical")
    if w := node.get("weapon"):
        out |= {f"item:category:{w['category']}", f"item:group:{w['group']}", f"item:base:{node.get('base', id_)}", f"item:damage:type:{w['type']}", "item:ranged" if w["range"] else "item:melee"}
    return out


# --- choosing for the player ---

LIKED = {"fighter": ("str", "con", "dex", "wis"), "barbarian": ("str", "con", "dex", "wis"), "champion": ("str", "cha", "con", "wis"), "guardian": ("str", "con", "wis", "dex"), "commander": ("int", "str", "con", "wis"), "exemplar": ("str", "con", "dex", "wis"),
         "monk": ("dex", "str", "wis", "con"), "ranger": ("dex", "wis", "con", "str"), "rogue": ("dex", "con", "wis", "cha"), "swashbuckler": ("dex", "cha", "con", "wis"), "gunslinger": ("dex", "wis", "con", "int"), "investigator": ("int", "dex", "con", "wis"),
         "inventor": ("int", "str", "con", "dex"), "alchemist": ("int", "dex", "con", "wis"), "magus": ("str", "int", "con", "dex"), "thaumaturge": ("cha", "str", "dex", "con"), "runesmith": ("int", "str", "con", "dex"), "summoner": ("cha", "con", "dex", "wis")}


def liked(build: Build) -> list[str]:
    first = LIKED.get(build.sheet.class_id) or (build.key, "dex", "con", "wis")
    return list(dict.fromkeys([*first, build.key, "con", "wis", "dex", "cha", "int", "str"]))


def handled(node: dict) -> str:
    """Whether the app plays something by itself, in part, or leaves it to the narrator."""
    if node.get("by") in ("app", "part", "story"):
        return node["by"]
    act = node.get("act") or {}
    counts = [r for r in node.get("rules", []) if r["key"] not in ("RollOption", "ItemAlteration")]
    if counts or node.get("prof") or node.get("focus") or act.get("strike") or act.get("damage") or act.get("degrees"):
        return "part" if act.get("cost") and not (act.get("strike") or act.get("damage") or act.get("degrees")) else "app"
    return "story"


def quick_pick(build: Build, need: dict, keep=False) -> list[str]:
    """A sound choice for whatever is still open. What was picked and fits stays."""
    options = build.options(need)
    ids = {o["id"] for o in options}
    pack, prefer = build.pack, build.pack.own.get("picks", {})
    out = [p for p in need["picked"] if keep or p in ids]
    if need["optional"]:
        return out
    key = need["key"]
    if {"sword", "axe"} <= ids:  # weapon groups: the one in hand
        mine = [n["weapon"]["group"] for i in build.items.values() if (n := pack.items.get(getattr(i, "ref", ""))) and n.get("weapon")]
        order = [*(g for g in mine if g in ids), "sword", *sorted(ids)]
    elif key.endswith(("boosts", "boost", "free")) or key.startswith("boosts.") or key == "class.key":
        order = [a for a in liked(build) if a in ids]
    elif key == "class.skills" or key.startswith("increase.") or key == "background.skills":
        best = pack.own.get("skills", {}).get(build.sheet.class_id, [])
        score = lambda s: (build.ranks.get(s, 0) if key.startswith("increase.") else 0, s in best, build.attributes.get(SKILLS.get(s, "int"), 0), -list(SKILLS).index(s) if s in SKILLS else -99)  # noqa: E731
        order = sorted(ids, key=score, reverse=True)
    else:
        mine = prefer.get(build.sheet.class_id, [])
        group = key.rpartition(".")[0]  # spells of one kind: rather a new one than the same once more
        taken = {p for n in build.needs if n["key"] != key and group in ("book.wizard", "book.witch", "book.magus", "spells." + key.split(".")[1] if key.count(".") > 1 else "") and n["key"].startswith(group + ".") for p in n["picked"]}
        rank = int(key.rpartition(".")[2]) if key.startswith("spells.") and key.rpartition(".")[2].isdigit() else 0

        def score(o):
            id_ = o["id"]
            node = pack.get(id_) or pack.spells.get(id_) or {}
            short = id_.partition(":")[2] or id_
            points = 60 - mine.index(short) if short in mine else 0
            points += 20 * (short in prefer.get("any", []))
            points -= 30 * bool(o.get("rare"))
            points += {"Player Core": 6, "Player Core 2": 5}.get(node.get("book", ""), 0)
            if "rank" in node:
                points += 8 * node["rank"] + 6 * bool(node.get("damage") or node.get("degrees")) + 4 * bool(node.get("degrees")) + 8 * (id_ in pack.own.get("spells", {})) - 60 * (id_ in taken) + 6 * (node["rank"] == rank)
            elif "category" in node:
                points += {"app": 8, "part": 4}.get(handled(node), 0) + node.get("level", 1)
            return points
        order = [o["id"] for o in sorted(options, key=lambda o: (-score(o), o["name"]))]
    for id_ in order:
        if len(out) >= need["count"]:
            break
        if id_ not in out:
            out.append(id_)
    while need["twice"] and out and len(out) < need["count"]:
        out.append(out[len(out) % max(1, len(order))])
    return out[:need["count"]]


def fill(sheet, items: dict, keep=False) -> None:
    """Chooses everything that is still open. One choice can open others, so it goes round until nothing is left."""
    for _ in range(12 + sheet.level):
        build = Build(sheet, items)
        # One group at a time: later choices look at what earlier ones brought.
        open_ = [n for n in build.needs if len(n["picked"]) < n["count"] and not n["optional"]]
        stuck = True
        done = 0
        for n in open_:
            n = next((x for x in build.needs if x["key"] == n["key"]), None)
            if not n or n["key"] == "background.free" and not build.sheet.choices.get("background.boost"):
                continue
            got = quick_pick(build, n, keep)
            if got != n["picked"]:
                sheet.choices[n["key"]] = got
                stuck = False
                done += 1
                if n["key"].startswith(("feat.", "increase.", "book.", "class.key", "heritage", "background.")) or n["grant"]:
                    build = Build(sheet, items)
                    if done > 6:
                        break
        if stuck:
            return
