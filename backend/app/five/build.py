"""A character as the rules see it: everything they were given by class, species, background and feats, what is still
to be chosen, and the numbers that follow from it."""

from dataclasses import dataclass, field

from . import items as things
from .dice import value
from .pack import TABLE, Pack, load

SHORT = {"str": "strength", "dex": "dexterity", "con": "constitution", "int": "intelligence", "wis": "wisdom", "cha": "charisma"}
SKILLS = {
    "Acrobatics": "dex", "Animal Handling": "wis", "Arcana": "int", "Athletics": "str", "Deception": "cha", "History": "int", "Insight": "wis", "Intimidation": "cha",
    "Investigation": "int", "Medicine": "wis", "Nature": "int", "Perception": "wis", "Performance": "cha", "Persuasion": "cha", "Religion": "int", "Sleight of Hand": "dex",
    "Stealth": "dex", "Survival": "wis",
}
XP = (0, 300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000, 100000, 120000, 140000, 165000, 195000, 225000, 265000, 305000, 355000)
STANDARD = (15, 14, 13, 12, 10, 8)
POINT_COST = {8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9}
UNKNOWN = "It isn't one of the choices"

# What quick build reaches for first, before anything else on the list.
FAVOURITES = {
    "bard": "vicious-mockery healing-word dissonant-whispers faerie-fire thunderwave cure-wounds shatter hold-person suggestion hypnotic-pattern fear dispel-magic greater-invisibility mass-cure-wounds",
    "cleric": "sacred-flame guidance toll-the-dead healing-word guiding-bolt bless shield-of-faith cure-wounds spiritual-weapon hold-person spirit-guardians revivify guardian-of-faith flame-strike mass-cure-wounds heal harm fire-storm sunburst mass-heal",
    "druid": "produce-flame starry-wisp guidance faerie-fire healing-word entangle thunderwave moonbeam flaming-sphere call-lightning conjure-animals ice-storm wall-of-fire insect-plague sunbeam fire-storm sunburst storm-of-vengeance",
    "paladin": "divine-favor shield-of-faith bless cure-wounds heroism magic-weapon aid lesser-restoration revivify dispel-magic death-ward",
    "ranger": "ensnaring-strike cure-wounds entangle longstrider spike-growth pass-without-trace lesser-restoration conjure-animals protection-from-energy stoneskin freedom-of-movement",
    "sorcerer": "fire-bolt sorcerous-burst shocking-grasp light mage-armor shield magic-missile burning-hands scorching-ray misty-step mirror-image fireball haste counterspell wall-of-fire greater-invisibility cone-of-cold disintegrate chain-lightning delayed-blast-fireball sunburst meteor-swarm",
    "warlock": "eldritch-blast chill-touch hex hellish-rebuke misty-step hold-person counterspell fly hypnotic-pattern banishment blight hold-monster",
    "wizard": "fire-bolt ray-of-frost light mage-hand mage-armor shield magic-missile sleep thunderwave misty-step scorching-ray mirror-image web fireball counterspell haste lightning-bolt ice-storm wall-of-fire greater-invisibility polymorph cone-of-cold hold-monster disintegrate chain-lightning delayed-blast-fireball power-word-stun meteor-swarm wish",
}
PREFER = {
    "invocation": "agonizing-blast pact-of-the-blade eldritch-mind devil-s-sight thirsting-blade eldritch-smite lifedrinker fiendish-vigor armor-of-shadows repelling-blast devouring-blade one-with-shadows",
    "metamagic": "quickened-spell empowered-spell twinned-spell heightened-spell subtle-spell careful-spell",
    "beast": "wolf brown-bear dire-wolf black-bear panther boar riding-horse giant-spider ape lion tiger warhorse rat cat constrictor-snake",
    "feat:origin": "alert savage-attacker skilled",
    "feat:epic-boon": "boon-of-combat-prowess boon-of-fate",
}


@dataclass
class Grant:
    """Something the character has, with where it came from and what was picked for it."""

    path: str
    name: str
    node: dict
    level: int = 1
    kind: str = "feature"
    ability: str = ""  # for species and feats that let you pick one
    text: str = ""
    picks: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class Known:
    """A spell the character can cast, and how."""

    id: str
    ability: str
    source: str
    always: bool = True
    free: str = ""  # a pool that pays for it, or "at_will"
    slots: bool = True  # can also be cast with a slot
    level: int = 0  # cast at this level when free
    ritual_only: bool = False
    trait: bool = False


def own_species(sheet, pack: Pack) -> dict:
    """A species the player made: traits borrowed from others, and own ones the narrator plays."""
    made = sheet.custom.get("species") or {}
    traits = []
    for ref in made.get("traits", []):
        kind, _, id_ = str(ref).partition("/")
        traits += [t for t in pack.species.get(kind, {}).get("traits", []) if t["id"] == id_ and t["id"] not in {x["id"] for x in traits}]
    if made.get("text"):
        traits.append({"id": "own", "name": made.get("name") or "Own traits", "text": str(made["text"]), "by": "story", "note": "The narrator plays this."})
    speed = made.get("speed", 30)
    return {"name": made.get("name") or "Own species", "size": made.get("size", "Medium"), "speed": speed if isinstance(speed, int) and 0 <= speed <= 120 else 30, "traits": traits}


def own_background(sheet) -> dict:
    made = sheet.custom.get("background") or {}
    feat = made.get("feat") if made.get("feat") in load().feats else "alert"
    abilities = list(dict.fromkeys(a for a in made.get("abilities", []) if a in SHORT))
    abilities += [a for a in SHORT if a not in abilities][:max(0, 3 - len(abilities))]
    skills = [s for s in dict.fromkeys(made.get("skills", [])) if s in SKILLS][:2]
    return {"name": made.get("name") or "Own background", "abilities": abilities[:3], "skills": skills, "tools": [], "tool_choice": {"count": 1, "from": "tool"}, "feat": feat, "equipment": [{"items": [], "gold": 50}]}


def bare(pick: str) -> str:
    return pick.split("#")[0]


class Build:
    def __init__(self, sheet, items: dict | None = None, pack: Pack | None = None):
        self.sheet, self.items, self.pack = sheet, items or {}, pack or load()
        self.kind = own_species(sheet, self.pack) if sheet.species == "custom" else self.pack.species.get(sheet.species)
        self.back = own_background(sheet) if sheet.background == "custom" else self.pack.backgrounds.get(sheet.background)
        self.level = sheet.level
        self.cls = self.pack.classes[sheet.class_id]
        self.row = self.cls["table"][str(self.level)]
        self.table = {name: self.row.get(name, 0) for name in TABLE}
        self.pb = self.row["pb"]
        self.slots = self.row.get("slots", [0] * 9)
        self.max_slot = max((i + 1 for i, n in enumerate(self.slots) if n), default=0)
        self.pact = (self.cls.get("spell") or {}).get("kind") == "pact"
        self.grants: list[Grant] = []
        self.needs: list[dict] = []
        self._collect()
        self._carried()
        self._abilities()
        self._proficiencies()
        self._mods()
        self._spells()
        self._pools()

    # --- what they were given ---

    def _collect(self) -> None:
        sheet, pack, cls = self.sheet, self.pack, self.cls
        if kind := self.kind:
            if kind.get("sizes"):
                self._add(Grant("species", kind["name"], {"choose": [{"id": "size", "name": "Size", "count": "1", "from": ["text:Medium,Small"]}]}, kind="species"))
            for t in kind["traits"]:
                if self.level >= t.get("min_level", 1):
                    self._add(Grant(f"species/{t['id']}", t["name"], t, t.get("min_level", 1), "species", text=t["text"]))
        if back := self.back:
            choose = [{"id": "boost", "name": "Ability increases: three points", "count": "3", "from": ["ability:" + ",".join(back["abilities"])], "twice": True}]
            if back.get("tool_choice"):
                choose.append({"id": "tool", "name": "Tool", "count": "1", "from": [back["tool_choice"]["from"]]})
            self._add(Grant("background", back["name"], {"choose": choose, "raises": "boost", "cap": 20, "tools": back["tools"], "skills": back["skills"], "proficient": "tool"}, kind="background"))
            self._add(Grant(f"background/{back['feat']}", pack.feats[back["feat"]]["name"], pack.feats[back["feat"]], 1, "feat", text=pack.feats[back["feat"]]["text"]))
        self._add(Grant("origin", "Languages", {"choose": [{"id": "languages", "name": "Languages besides Common", "count": "2", "from": ["language"]}], "language": "languages"}, kind="background"))
        choose = [{"id": "skills", "name": f"{cls['name']} skills", "count": str(cls["skills"]["count"]), "from": ["skill:" + ",".join(cls["skills"]["from"])]}]
        if cls.get("tool_choice"):
            choose.append({"id": "tools", "name": "Tools", "count": str(cls["tool_choice"]["count"]), "from": [cls["tool_choice"]["from"]]})
        self._add(Grant("class", cls["name"], {"choose": choose, "proficient": "skills", "proficient2": "tools"}, kind="class"))

        rows = {lv: self.cls["table"][str(lv)]["features"] for lv in range(1, 21)}
        count = {}
        for row in rows.values():
            for f in row:
                count[f] = count.get(f, 0) + 1
        seen = set()
        for lv in range(1, self.level + 1):
            for f in rows[lv]:
                node = pack.features[f]
                many = count[f] > 1 and node.get("choose") and not f.endswith(("-subclass", "-mystic-arcanum", "-metamagic"))
                path = f"{f}@{lv}" if many else f
                if path in seen or (f.endswith("-subclass") and f in seen):
                    continue
                seen |= {path, f}
                self._add(Grant(path, node["name"], node, lv, text=node["text"]))
        if self.subclass:
            for lv, row in self.pack.subclasses[self.subclass]["levels"].items():
                if int(lv) <= self.level:
                    for f in row:
                        self._add(Grant(f, pack.features[f]["name"], pack.features[f], int(lv), "subclass", text=pack.features[f]["text"]))
        for group, nodes in (("feats", pack.feats), ("features", pack.features)):  # given by hand
            for id_ in sheet.overrides.get(group, []):
                if id_ in nodes and id_ not in seen:
                    self._add(Grant(f"extra/{id_}", nodes[id_]["name"], nodes[id_], self.level, "extra", text=nodes[id_]["text"]))
        if casting := cls.get("spell"):
            extra = sum(m["value"] for g in self.grants for m in g.node.get("mods", []) if m["k"] == "cantrips")
            own, choose = sheet.class_id, []
            if total := self.row["cantrips"] + extra:
                choose.append({"id": "cantrips", "name": "Cantrips", "count": str(total), "from": [f"spell:{own}:0"]})
            if casting["book"]:
                choose.append({"id": "book", "name": "Spells in your spellbook", "count": str(4 + 2 * self.level), "from": [f"spell:{own}:1-slots"], "more": True})
            lists = next((m["names"] for g in self.grants for m in g.node.get("mods", []) if m["k"] == "spell_lists"), [own])
            choose.append({"id": "prepared", "name": "Prepared spells", "count": str(self.row["prepared"]), "change": casting["change"],
                           "from": ["book:1-slots"] if casting["book"] else [f"spell:{x}:1-slots" for x in lists]})
            self._add(Grant("spells", "Spells", {"choose": choose}, kind="spells"))

    def _add(self, grant: Grant) -> None:
        """Adds it, asks for its choices, and follows what was picked."""
        self.grants.append(grant)
        node = grant.node
        chosen: list[tuple[dict, str]] = []
        for c in node.get("choose", []):
            key = f"{grant.path}.{c['id']}"
            count = int(value(c["count"], self._level_env()))
            picks = list(self.sheet.choices.get(key, []))
            grant.picks[c["id"]] = picks[:max(count, 0)]
            if grant.path == "background/magic-initiate" and c["id"] == "list" and self.back.get("feat_list"):  # the background decides
                grant.picks["list"] = [self.back["feat_list"]]
                continue
            if count > 0:
                self.needs.append({"key": key, "id": c["id"], "name": c["name"], "count": count, "picked": picks, "from": c["from"], "twice": c.get("twice", False), "more": c.get("more", False),
                                   "change": c.get("change", ""), "of": grant.name, "level": grant.level, "path": grant.path, "grant": grant})
            chosen += [(c, p) for p in picks[:max(count, 0)]]
        if "ability" in grant.picks and not node.get("raises"):
            grant.ability = (grant.picks["ability"] or [""])[0]
        for c, pick in chosen:
            for source in c["from"]:
                kind, _, rest = source.partition(":")
                pool = {"options": node.get("options") or {}, "feat": self.pack.feats, "invocation": self.pack.invocations, "metamagic": self.pack.metamagic}.get(kind)
                if pool is not None and bare(pick) in pool:
                    child = pool[bare(pick)]
                    made = Grant(f"{grant.path}.{c['id']}/{pick}", child["name"], child, grant.level, kind if kind != "options" else grant.kind, text=child.get("text", ""))
                    self._add(made)
                    if kind == "options" and grant.ability and not made.ability:
                        made.ability = grant.ability
                    break

    @property
    def subclass(self) -> str:
        picks = self.sheet.choices.get(f"{self.sheet.class_id}-subclass.subclass", [])
        return picks[0] if picks and picks[0] in self.pack.subclasses and self.level >= 3 else ""

    def _level_env(self) -> dict:
        return {"level": self.level, "pb": self.pb, "slots": self.max_slot, "all": 999, "half": 0.5, **self.table}

    # --- numbers ---

    def _abilities(self) -> None:
        scores = {a: self.sheet.base.get(a, 10) for a in SHORT}
        self.choice_score: dict[str, str] = {}
        for g in self.grants:
            if raised := g.node.get("raises"):
                for a in g.picks.get(raised, []):
                    if a in scores:
                        scores[a] = max(scores[a], min(g.node.get("cap", 20), scores[a] + 1))
                        self.choice_score[g.path] = a
        for a, n in (self.sheet.custom.get("raised") or {}).items():  # by manuals and tomes
            scores[a] = max(scores[a], min(30, scores[a] + n))
        self.chosen_scores = dict(scores)
        for g in self.grants:
            for m in g.node.get("mods", []):
                if m["k"] == "ability":
                    for a in m["names"]:
                        scores[a] = max(scores[a], min(m["max"], scores[a] + m["value"]))
                elif m["k"] == "score":
                    scores[m["ability"]] = max(scores[m["ability"]], m["value"])
                elif m["k"] == "might" and any(x["k"] == "score" and x["ability"] == "str" for o in self.grants if o.kind == "item" for x in o.node.get("mods", [])):
                    scores["str"] = max(scores["str"], min(30, max(x["value"] for o in self.grants if o.kind == "item" for x in o.node.get("mods", []) if x["k"] == "score" and x["ability"] == "str") + 4))
        for m in (m for e in self.sheet.effects for m in e.get("mods", []) if m["k"] == "score"):  # a potion
            scores[m["ability"]] = max(scores[m["ability"]], m["value"])
        for a in SHORT:
            if (fixed := self.sheet.overrides.get(a)) is not None:
                scores[a] = fixed
        self.scores = scores

    def mod(self, ability: str) -> int:
        return (self.scores[ability] - 10) // 2

    def _proficiencies(self) -> None:
        cls = self.cls
        self.skills: dict[str, str] = {}
        self.expert: set[str] = set()
        self.saves, self.armor, self.weapons = set(cls["saves"]), set(cls["armor"]) | ({"shield"} if cls["shields"] else set()), set(cls["weapons"])
        self.tools: dict[str, str] = {t: cls["name"] for t in cls["tools"]}
        self.languages = ["Common"]
        self.masteries: set[str] = set()
        for g in self.grants:
            for s in g.node.get("skills", []):
                self.skills.setdefault(s, g.name)
            for t in g.node.get("tools", []):
                self.tools.setdefault(t, g.name)
            for key in ("proficient", "proficient2"):
                for p in g.picks.get(g.node.get(key, ""), []):
                    (self.skills if p in SKILLS else self.tools).setdefault(p, g.name)
            self.expert |= set(g.picks.get(g.node.get("expertise", ""), []))
            self.languages += g.picks.get(g.node.get("language", ""), [])
            if g.node.get("mastery"):
                self.masteries |= set(g.picks.get("weapons", []))
            for m in g.node.get("mods", []):
                if m["k"] == "prof":
                    {"save": self.saves, "armor": self.armor, "weapon": self.weapons}.get(m["what"], set()).update(m["names"])
                    if m["what"] == "language":
                        self.languages += m["names"]
        for s in self.sheet.overrides.get("skills", []):
            self.skills.setdefault(s, "added by hand")

    def _carried(self) -> None:
        """Magic items count like any other gift while they are worn, held or, for potions and the like, carried."""
        self.weapon_refs = self.pack.weapon_refs
        for key, item, node in things.grants(self):
            self.pb += sum(m["value"] for m in node["mods"] if m["k"] == "pb")
            self.grants.append(Grant(f"item/{key}", item.name, node, kind="item", text=" ".join(things.of(self.pack, item)[1]["text"].split())[:900] if item.equipped or node.get("carried") else ""))

    def _mods(self) -> None:
        """Everything lasting, with where it comes from. Which of it counts right now is decided at the table."""
        self.mods: list[dict] = []
        for g in self.grants:
            for m in g.node.get("mods", []):
                made = {**m, "_from": m.get("name") or g.name, "_path": g.path, "_ability": g.ability}
                for link in ("choice", "dtype_choice"):
                    if link in m:
                        made["_" + link] = [bare(p) for p in g.picks.get(m[link], [])]
                self.mods.append(made)
        self.casting = self.cls["spell"]["ability"] if self.cls.get("spell") else ""

    def of(self, kind: str) -> list[dict]:
        return [m for m in self.mods if m["k"] == kind]

    def env(self, **more) -> dict:
        ability = more.pop("ability", None) or self.casting
        out = {**self._level_env(), **{a: self.mod(a) for a in SHORT}, "str_score": self.scores["str"], "choice_score": 0, "tier": 1 + (self.level >= 5) + (self.level >= 11) + (self.level >= 17),
               "spell": self.mod(ability) if ability else 0, "slot": 0, "up": 0, "mark_die": max([6, *(m["value"] for m in self.of("mark_die"))]), "target_type": "", "rounds": 0}
        out["caster_spell"] = out["spell"]
        if self.sheet.class_id in ("cleric", "paladin") and not self.casting:
            out["spell"] = 0
        return out | more

    # --- spells ---

    def _spells(self) -> None:
        self.spells: dict[str, Known] = {}
        spells = self.pack.spells

        def know(id_, **f):
            if id_ in spells:
                new = Known(id=id_, **{"ability": self.casting, **f})
                old = self.spells.get(id_)
                if old is None or (new.free and not old.free):
                    if old:
                        new.slots = new.slots or old.slots
                    self.spells[id_] = new

        own = next((g for g in self.grants if g.path == "spells"), None)
        self.book = []
        if own:
            for s in own.picks.get("cantrips", []):
                know(s, source=self.cls["name"])
            self.book = list(own.picks.get("book", []))
        for g in self.grants:
            if key := g.node.get("book"):
                self.book += [s for s in g.picks.get(key, []) if s not in self.book]
        if own:
            for s in own.picks.get("prepared", []):
                know(s, source=self.cls["name"], always=False)
        for g in self.grants:
            ability = g.ability or self.casting or "cha"
            for m in g.node.get("mods", []):
                if m["k"] == "spell" and self.level >= m["level"]:
                    for s in m["ids"]:
                        free = m.get("free", "")
                        know(s, source=g.name, ability=ability if m.get("trait") or not self.casting else self.casting, free=free,
                             slots=free != "at_will", trait=bool(m.get("trait")))
            for key in ("always", "always2"):
                for s in g.picks.get(g.node.get(key, ""), []):
                    know(s, source=g.name, ability=g.ability or self.casting or "cha")
            for s in g.picks.get(g.node.get("free_spell", ""), []):
                know(s, source=g.name, ability=g.ability or "int", free=f"{g.path}.free")
            for key in g.node.get("at_will", []):
                for s in g.picks.get(key, []):
                    know(s, source=g.name, free="at_will", level=spells[s]["level"] if s in spells else 0)
            if key := g.node.get("signature"):
                for i, s in enumerate(g.picks.get(key, []), 1):
                    know(s, source=g.name, free=f"signature-{i}", level=3)
            if g.node.get("arcanum"):
                for lv in (6, 7, 8, 9):
                    for s in g.picks.get(f"arcanum-{lv}", []):
                        know(s, source=g.name, free=f"arcanum-{lv}", slots=False, level=lv)
        for s in self.sheet.overrides.get("spells", []):
            know(s, source="added by hand", ability=self.casting or "cha")
        for m in self.of("free_cast"):
            for id_, k in self.spells.items():
                if m["source"] in self._path_of(id_) and spells[id_]["level"] and not k.free:
                    k.free = m["pool"]
        if self.of("ritual_book"):
            for s in self.book:
                if s not in self.spells and spells.get(s, {}).get("ritual"):
                    self.spells[s] = Known(s, self.casting, "Spellbook", False, ritual_only=True)

    def _path_of(self, spell: str) -> str:
        return next((g.path for g in self.grants for m in g.node.get("mods", []) if m["k"] == "spell" and spell in m["ids"]), "")

    # --- counted uses ---

    def _pools(self) -> None:
        self.pools: dict[str, dict] = {}
        env = self.env()
        for g in self.grants:
            for id_, p in (g.node.get("pools") or {}).items():
                top = int(value(p["max"], env))
                if top > 0:
                    short = p.get("short", 0)
                    self.pools[id_] = {**p, "max": top, "short": 0 if not short else value(str(short), env), "of": g.name}
            if g.picks.get(g.node.get("free_spell", "")):
                self.pools[f"{g.path}.free"] = {"name": f"Free {self.pack.spells.get(g.picks[g.node['free_spell']][0], {}).get('name', 'spell')}", "max": 1, "short": 0, "long": "all", "of": g.name}

    def left(self, pool: str) -> int:
        return max(0, self.pools[pool]["max"] - self.sheet.used.get(pool, 0)) if pool in self.pools else 0

    def slots_left(self, level: int) -> int:
        return max(0, self.slots[level - 1] - self.sheet.slots_used[level - 1]) if 1 <= level <= 9 else 0

    # --- hit points ---

    @property
    def max_hp(self) -> int:
        die, con = self.cls["hit_die"], self.mod("con")
        rolled = self.sheet.hp_rolls
        total = max(1, die + con)
        for i in range(self.level - 1):
            total += max(1, (rolled[i] if i < len(rolled) else die // 2 + 1) + con)
        return total + sum(value(m["value"], self.env()) for m in self.of("hp"))

    # --- choosing ---

    def options(self, need: dict) -> list[dict]:
        """Everything that may be picked, each with a name and a text."""
        out: dict[str, dict] = {}
        for source in need["from"]:
            for o in self._options(source, need):
                out.setdefault(o["id"], o)
        return list(out.values())

    def _options(self, source: str, need: dict):
        pack, (kind, *rest) = self.pack, source.split(":")
        plain = lambda ids, text=lambda i: "": [{"id": i, "name": i, "text": text(i)} for i in ids]  # noqa: E731
        node = need["grant"].node
        match kind:
            case "options":
                return [{"id": k, "name": o["name"], "text": o.get("text", "")} for k, o in node["options"].items()]
            case "subclass":
                return [{"id": k, "name": pack.subclasses[k]["name"], "text": pack.subclasses[k]["text"]} for k in self.cls["subclasses"]]
            case "feat":
                taken = [bare(p) for n in self.needs if any(f.startswith("feat") for f in n["from"]) and n["key"] != need["key"] for p in n["picked"]]
                taken += [self.back["feat"]] if self.back else []
                return [{"id": k, "name": f["name"], "text": f["text"]} for k, f in pack.feats.items()
                        if f["type"] == rest[0] and need["level"] >= f["min_level"] and (f["repeat"] or k not in taken)
                        and not (f.get("needs_ability") and max(self.scores[a] for a in f["needs_ability"]["any"]) < f["needs_ability"]["min"])]
            case "mastery":
                return [{"id": k, "name": e["name"], "text": f"{pack.masteries[e['weapon']['mastery']]['name']}: {pack.masteries[e['weapon']['mastery']]['text']}"}
                        for k, e in pack.equipment.items() if (w := e.get("weapon")) and w.get("mastery") and self.wields(w) and not (rest and w.get("ranged"))]
            case "skill":
                if rest[0] == "any":
                    names = SKILLS
                elif rest[0] == "class":
                    names = self.cls["skills"]["from"]
                elif rest[0] == "proficient":
                    names = [s for s in self.skills if s not in self.expert or s in need["picked"]]
                    return plain(names)
                else:
                    names = rest[0].split(",")
                if node.get("expertise") == need["id"]:  # a skill you already have
                    return plain([s for s in names if s in self.skills and (s not in self.expert or s in need["picked"])])
                mine = {s for s, by in self.skills.items() if by != need["of"]}
                return plain([s for s in names if s not in mine])
            case "tool":
                return plain([e["name"] for e in pack.equipment.values() if "tools" in e["kinds"] and e["name"] not in self.tools or e["name"] in need["picked"]])
            case "instrument" | "gaming" | "instrument_or_artisan":
                kinds = {"instrument": {"musical-instruments"}, "gaming": {"gaming-sets"}, "instrument_or_artisan": {"musical-instruments", "artisans-tools"}}[kind]
                return plain([e["name"] for e in pack.equipment.values() if kinds & set(e["kinds"])])
            case "language":
                return plain([x for x in pack.info["languages"] if x != "Common" and x not in ("Druidic", "Thieves' Cant", "Thieves’ Cant") and (self.languages.count(x) == 0 or x in need["picked"])])
            case "ability":
                return [{"id": a, "name": SHORT[a].capitalize(), "text": f"Now {self.scores[a]}"} for a in rest[0].split(",")]
            case "damage" | "text":
                return [{"id": x, "name": x.replace("-", " ").capitalize(), "text": ""} for x in rest[0].split(",")]
            case "melee_weapon":
                return [{"id": k, "name": e["name"], "text": f"{e['weapon']['dice']} {e['weapon']['type']}"} for k, e in pack.equipment.items() if e.get("weapon") and not e["weapon"].get("ranged")]
            case "beast":
                return [{"id": k, "name": m["name"], "text": beast_text(m)} for k, m in pack.monsters.items() if m["type"] == "beast" and self.may_become(m)]
            case "invocation":
                have = {bare(p) for p in need["picked"]}
                out = []
                for k, f in pack.invocations.items():
                    if self.level >= f.get("min_level", 1) and (not f.get("needs") or f["needs"] in have):
                        times = 1 + sum(bare(p) == k for p in need["picked"]) if f.get("repeat") else 1
                        out += [{"id": k if i == 0 else f"{k}#{i + 1}", "name": f["name"] + (f" ({i + 1})" if i else ""), "text": f["text"]} for i in range(times)]
                return out
            case "metamagic":
                return [{"id": k, "name": f["name"], "text": f["text"]} for k, f in pack.metamagic.items()]
            case "known":
                known = [k for k in self.spells.values() if rest[0] in pack.spells[k.id]["classes"] and pack.spells[k.id]["level"] == 0]
                attack = lambda s: any(o["op"] == "spell_attack" for o in s.get("ops", []))  # noqa: E731
                return [spell_option(k.id, pack.spells[k.id]) for k in known if (attack(pack.spells[k.id]) if rest[1] == "attack" else pack.spells[k.id].get("damage"))]
            case "book":
                low, high = self._levels(rest[0])
                return [spell_option(s, pack.spells[s]) for s in self.book if s in pack.spells and low <= pack.spells[s]["level"] <= high and (len(rest) < 2 or pack.spells[s]["cost"] == rest[1])]
            case "spell":
                lists = [rest[0]] if not rest[0].startswith("@") else need["grant"].picks.get(rest[0][1:], [])
                low, high = self._levels(rest[1] if len(rest) > 1 else "")
                extra = rest[2] if len(rest) > 2 else ""
                return [spell_option(k, s) for k, s in pack.spells.items() if (lists == ["any"] or set(lists) & set(s["classes"])) and low <= s["level"] <= high
                        and (not extra or s["school"] == extra or (extra == "ritual" and s.get("ritual")))]
        raise ValueError(f"Unknown source of choices: {source}")

    def _levels(self, text: str) -> tuple[int, int]:
        if not text:
            return 0, self.max_slot
        low, _, high = text.partition("-")
        return int(low), self.max_slot if high == "slots" else int(high or low)

    def wields(self, weapon: dict) -> bool:
        """Is the character trained with it?"""
        for w in self.weapons:
            group, _, props = w.partition(":")
            if weapon["group"] == group and (not props or set(props.split(",")) & set(weapon.get("props", []))):
                return True
        return False

    def may_become(self, beast: dict) -> bool:
        top = 0.25 if self.level < 4 else 0.5 if self.level < 8 else 1
        return beast["cr"] <= top and (self.level >= 8 or "fly" not in beast["speed"])

    def problems(self) -> list[dict]:
        """What still has to be chosen, and what isn't legal."""
        out = []
        for n in self.needs:
            legal = {o["id"]: o for o in self.options(n)}
            wrong = [p for p in n["picked"][:n["count"]] if p not in legal]
            twice = [] if n["twice"] else [p for p in set(n["picked"]) if n["picked"].count(p) > 1]
            missing = min(n["count"], len(legal) if not n["twice"] else n["count"]) - len(n["picked"])
            if n["key"] == "background.boost" and max((n["picked"].count(p) for p in n["picked"]), default=0) > 2:
                wrong.append("three points in one ability")
            if wrong or twice:
                out.append({"key": n["key"], "text": f"{n['name']} ({n['of']}): {', '.join(nice(self.pack, w) for w in wrong + twice)} can't be picked here"})
            elif missing > 0:
                out.append({"key": n["key"], "missing": missing, "text": f"{n['name']} ({n['of']}): {missing} more to pick"})
        return out


def nice(pack: Pack, id_: str) -> str:
    for group in ("spells", "feats", "invocations", "metamagic", "subclasses", "equipment", "monsters"):
        if id_ in getattr(pack, group):
            return getattr(pack, group)[id_]["name"]
    return id_.replace("-", " ")


def spell_option(id_: str, s: dict) -> dict:
    kind = "Cantrip" if not s["level"] else f"Level {s['level']}"
    return {"id": id_, "name": s["name"], "level": s["level"], "text": f"{kind}, {s['time'].split(',')[0].lower()}, {s['range'].lower()}, {s['duration'].lower()}. {s['text']}", "by": s["by"]}


def beast_text(m: dict) -> str:
    acts = ", ".join(f"{a['name']} +{a['bonus']}" for a in m.get("acts", []) if "bonus" in a and a.get("damage"))
    return f"Challenge {m['cr']}, armor {m['ac']}, {m['hp']} hit points. {acts}"


# --- filling in by itself ---


def quick_pick(build: Build, need: dict, keep: bool = False) -> list[str]:
    """Sensible picks for whoever doesn't want to choose, kept beside what was already picked. `keep`: also what breaks the rules."""
    options = [o["id"] for o in build.options(need)]
    kept = [p for p in need["picked"] if keep or p in options or p.partition("#")[1]][:need["count"]]
    if not need["twice"]:
        kept = list(dict.fromkeys(kept))
    if len(kept) >= need["count"]:
        return kept
    best, source, spells = build.cls["best"], need["from"][0], build.pack.spells
    kind = source.split(":")[0]
    if need["key"] == "background.boost":
        order = [a for a in best if a in options]
        return (kept + [order[0], order[1], order[0]])[:3] if not kept else (kept + [a for a in order if kept.count(a) < 1])[:3]
    if need["twice"]:  # ability score improvement: finish the odd one, else the best that still has room
        room = lambda a: build.chosen_scores[a] + kept.count(a) < 20  # noqa: E731
        while len(kept) < need["count"]:
            kept.append(next((a for a in best if a in options and room(a)), options[0]))
        return kept
    favourite = []
    if kind in ("spell", "book"):
        wanted = [s for s in FAVOURITES.get(build.sheet.class_id, "").split() if s in options]
        rest = sorted((s for s in options if s not in wanted), key=lambda s: (spells[s]["by"] == "story", -spells[s]["level"], s))
        deep = sorted(wanted, key=lambda s: -spells[s]["level"])
        mixed = [x for pair in zip(deep, wanted) for x in pair]  # some of the strongest, some of the classics
        favourite = mixed + rest
        already = {p for n in build.needs if n["key"] != need["key"] and n["from"][0].split(":")[0] == kind for p in n["picked"]} if kind == "spell" else set()
        favourite = [s for s in favourite if s not in already] + [s for s in favourite if s in already]
    elif kind == "skill":
        favourite = sorted(options, key=lambda s: best.index(SKILLS[s]) if s in SKILLS else 9)
    elif kind == "mastery":
        carried = [build.pack.find_item(i.name) for i in build.items.values()]
        usual = ["longsword", "greatsword", "longbow", "shortsword", "greataxe", "handaxe", "dagger", "rapier"] if best[0] == "str" else ["shortsword", "longbow", "shortbow", "rapier", "scimitar", "dagger"]
        favourite = [i for i in [*carried, *usual] if i in options]
    elif kind == "feat" and "general" in source:
        favourite = ["ability-score-improvement"]
    elif kind == "ability":
        favourite = [a for a in best if a in options and build.chosen_scores[a] < 20]
    elif kind == "text" and need["id"] == "size":
        favourite = ["Medium"]
    elif kind in PREFER or source in PREFER:
        favourite = PREFER.get(source, PREFER.get(kind, "")).split()
    elif need["id"] == "style" or source == "feat:fighting-style":
        favourite = ["archery" if best[0] == "dex" else "defense", "defense", "great-weapon-fighting"]
    elif need["id"] == "weapon":
        favourite = ["longsword"]
    for pick in [*favourite, *options]:
        if len(kept) >= need["count"]:
            break
        if pick in options and pick not in kept:
            kept.append(pick)
    return kept


def fill(sheet, items=None, pack: Pack | None = None, keep: bool = False) -> Build:
    """Quick build: everything still open is picked. What the player chose stays."""
    if not sheet.base:
        pack = pack or load()
        sheet.base = dict(zip(pack.classes[sheet.class_id]["best"], STANDARD))
    for _ in range(60):
        build = Build(sheet, items, pack)
        for need in build.needs:
            picks = quick_pick(build, need, keep)
            if picks != need["picked"] and not (len(picks) < need["count"] and picks == need["picked"]):
                sheet.choices[need["key"]] = picks
                break  # it can open or close other choices
        else:
            return build
    return Build(sheet, items, pack)


def starting_gear(sheet, pack: Pack | None = None, class_option: int = 0, background_option: int = 0, bought: dict[str, int] | None = None) -> tuple[list[dict], int]:
    """(items, gold) from class and background, packs opened, with sensible things worn."""
    pack = pack or load()
    out: dict[str, dict] = {}
    gold = 0
    bundles = [pack.classes[sheet.class_id]["equipment"][class_option]]
    if back := own_background(sheet) if sheet.background == "custom" else pack.backgrounds.get(sheet.background):
        bundles.append(back["equipment"][background_option])
    bundles.append({"items": list((bought or {}).items()), "gold": 0})

    def add(id_, count):
        item = pack.equipment[id_]
        for inner, n in item.get("contents", []):
            if inner in pack.equipment:
                add(inner, n * count)
        if not item.get("contents"):
            if id_ in out:
                out[id_]["count"] += count
            else:
                out[id_] = {"name": item["name"], "count": count, "ref": id_, "description": "", "equipped": False}

    for b in bundles:
        gold += b["gold"]
        for id_, count in b["items"]:
            add(id_, count)
    armor = [i for i in out.values() if (pack.equipment[i["ref"]].get("armor") or {}).get("kind") not in (None, "shield")]
    if armor:
        max(armor, key=lambda i: pack.equipment[i["ref"]]["armor"]["base"])["equipped"] = True
    weapons = [i for i in out.values() if (w := pack.equipment[i["ref"]].get("weapon")) and not w.get("ranged")]
    if weapons:
        max(weapons, key=lambda i: value(pack.equipment[i["ref"]]["weapon"]["dice"], {}))["equipped"] = True
    for i in out.values():
        two = any("two-handed" in pack.equipment[w["ref"]]["weapon"].get("props", []) for w in weapons if w["equipped"])
        if i["ref"] == "shield" and not two:
            i["equipped"] = True
    return list(out.values()), gold


