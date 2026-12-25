"""Works out a character from what was chosen: skills, attributes, Edges and Foci at every level, and what is still open."""
from ..rules import CWN_SKILLS, CwnSheet, cwn_modifier
from .pack import load

SHORT = {"str": "strength", "dex": "dexterity", "con": "constitution", "int": "intelligence", "wis": "wisdom", "cha": "charisma"}
STANDARD = (14, 12, 11, 10, 9, 7)
COMBAT = ("punch", "shoot", "stab")
COST = (1, 2, 3, 4, 5)  # skill points to reach level 0, 1, 2, 3, 4; also the first to fifth raise of an attribute
FROM = (1, 1, 3, 6, 9)  # character level that needs
XP = [0, 3, 6, 12, 18, 27, 39, 54, 72, 93]
FOCUS_AT, EDGE_AT, NATURAL_AT = (2, 5, 7, 10), (5,), (1, 3, 5, 7, 10)
MOST = 10
KINDS = {"any": tuple(CWN_SKILLS), "combat": COMBAT, "punch-stab": ("punch", "stab"), "noncombat": tuple(s for s in CWN_SKILLS if s not in COMBAT)}


def kinds(word: str) -> tuple[str, ...]:
    return KINDS.get(word, (word,) if word else ())


class Build:
    def __init__(self, sheet: CwnSheet):
        self.pack, self.sheet = load(), sheet
        self.type = self.pack.types.get(sheet.class_id) or self.pack.types["custom"]
        self.needs: list[dict] = []
        self.wrong: list[dict] = []
        self.skills: dict[str, int] = {}
        self.credit: dict[str, int] = {}  # points from a Focus that didn't reach the next level
        self.edges: list[str] = []
        self.foci: dict[str, int] = {}
        self.gifts: dict[str, str] = {}  # the skill or attribute chosen for an Edge or Focus
        self.points = 0
        self.features: list[dict] = []
        best = sorted(SHORT, key=lambda a: -self.type["attributes"][a])
        self.scores = {a: sheet.base.get(a) or STANDARD[best.index(a)] for a in SHORT}
        self.raised = 0
        self.natural: dict[str, int] = {}
        self.start()
        for level in range(2, sheet.level + 1):
            self.grow(level)
        self.finish()

    # --- asking ---

    def need(self, key: str, name: str, count: int, options: list[dict], *, of="", level=1, optional=False, twice=False, text="", kind="") -> list[str]:
        legal = {o["id"] for o in options}
        picked = self.sheet.choices.get(key, [])
        self.needs.append({"key": key, "name": name, "count": count, "picked": picked[:count] if not twice else picked, "of": of or name, "level": level, "twice": twice, "optional": optional, "options": options, "text": text, "kind": kind})
        good = [p for p in picked[:count] if p in legal]
        for p in picked[:count]:
            if p not in legal:
                self.wrong.append({"key": key, "text": f"{name}: {self.label(p)} can't be chosen here"})
        if len(picked) < count and not optional:
            self.wrong.append({"key": key, "text": f"{name}: choose {count - len(picked)} more", "missing": True})
        return good

    def label(self, id_: str) -> str:
        bare = id_.partition(":")[0]
        for group in (self.pack.foci, self.pack.edges, self.pack.items, self.pack.skills):
            if bare in group:
                return group[bare]["name"]
        return SHORT.get(bare, bare).capitalize()

    def skill_options(self, names, *, start=False) -> list[dict]:
        out = []
        for s in dict.fromkeys(names):
            now = self.skills.get(s, -1)
            if start and now >= 1:
                continue  # nobody begins with more than level 1
            out.append({"id": s, "name": self.pack.skills[s]["name"] + (" to level 1" if now == 0 and start else ""), "text": self.pack.skills[s]["text"]})
        return out

    # --- the first level ---

    def pick_skill(self, skill: str) -> None:
        self.skills[skill] = self.skills.get(skill, -1) + 1

    def bonus(self, key: str, word: str, of: str, level: int) -> str:
        """The skill that comes with an Edge or a Focus. Later in life it is worth three skill points."""
        if not word:
            return ""
        names = kinds(word)
        if level == 1:
            names = [s for s in names if self.skills.get(s, -1) < 1] or tuple(CWN_SKILLS)  # already as good as anyone starts: something else
        if len(names) == 1:
            skill = names[0]
        else:
            got = self.need(key, f"Skill from {of}", 1, self.skill_options(names, start=level == 1), of=of, level=level)
            if not got:
                return ""
            skill = got[0]
        if level == 1:
            self.pick_skill(skill)
        else:
            self.credit[skill] = self.credit.get(skill, 0) + 3
            while (now := self.skills.get(skill, -1)) < 4 and self.credit[skill] >= COST[now + 1]:
                self.credit[skill] -= COST[now + 1]
                self.skills[skill] = now + 1
            if self.skills[skill] >= 4:
                self.points += self.credit.pop(skill)
        return skill

    def start(self) -> None:
        pack, sheet = self.pack, self.sheet
        back = pack.backgrounds.get(sheet.background)
        if sheet.background == "custom" and (own := sheet.custom.get("background")):
            back = {"name": str(own.get("name") or "Own background"), "free": own.get("free") if own.get("free") in CWN_SKILLS else "notice", "learning": ["any"]}
        if back:
            free = kinds(back["free"])
            if len(free) > 1:
                free = self.need("background.free", "Skill you grew up with", 1, self.skill_options(free, start=True), of=back["name"])
            for s in free:
                self.pick_skill(s)
            names = [s for w in back["learning"] for s in kinds(w)]
            for s in self.need("background.learned", "Skills you learned", 2, self.skill_options(sorted(set(names), key=list(CWN_SKILLS).index), start=True), of=back["name"]):
                self.pick_skill(s)
        for e in self.need("edges", "Edges", 2, self.edge_options(1), text="What sets you apart from everyone else on the street."):
            self.take_edge(e, 1)
        count = 1 + self.edges.count("focused")
        for f in self.need("focus.1", "Focus" if count == 1 else "Foci", count, self.focus_options(1, sheet.choices.get("focus.1", [])), text="Something you are unusually good at. Many have a second level you can take later."):
            self.take_focus(f, 1)
        for s in self.need("skill.free", "One more skill", 1, self.skill_options(CWN_SKILLS, start=True), text="Anything you like."):
            self.pick_skill(s)

    def edge_options(self, level: int) -> list[dict]:
        return [{"id": k, "name": e["name"], "text": e["text"]} for k, e in self.pack.edges.items() if k not in self.edges or k == "focused" and level > 1]

    def take_edge(self, id_: str, level: int) -> None:
        edge = self.pack.edges[id_]
        self.edges.append(id_)
        self.features.append({"name": edge["name"], "text": edge["text"], "level": level, "of": "edge", "id": id_})
        if id_ == "prodigy":
            for a in self.need("edge.prodigy", "Prodigy: the attribute that becomes 18", 1, [{"id": k, "name": n.capitalize(), "text": ""} for k, n in SHORT.items() if k != "con"], of=edge["name"], level=level):
                self.scores[a], self.gifts["prodigy"] = 18, a
        if id_ == "voice-of-the-people":
            self.take_focus("pop-idol", level)
            self.take_focus("pop-idol:2", level)
        self.gifts[id_] = self.bonus(f"edge.skill.{id_}", edge["skill"], edge["name"], level) or self.gifts.get(id_, "")

    def focus_options(self, level: int, also: list[str] = ()) -> list[dict]:
        """`also`: picked in the same breath, so the second level of one of them can be picked too."""
        out = []
        for k, f in self.pack.foci.items():
            have = self.foci.get(k, 0)
            if not have:
                out.append({"id": k, "name": f["name"], "text": f["text"]})
            if (have == 1 or not have and k in also and len(also) > 1) and f["most"] > 1:
                out.append({"id": f"{k}:2", "name": f"{f['name']}, level 2", "text": f["text"].rpartition("Level 2:")[2].strip()})
        return out

    def take_focus(self, pick: str, level: int) -> None:
        id_, _, second = pick.partition(":")
        focus = self.pack.foci[id_]
        if second and not self.foci.get(id_) or not second and self.foci.get(id_):
            return
        self.foci[id_] = 2 if second else 1
        head, _, two = focus["text"].partition("Level 2:")
        self.features.append({"name": focus["name"] + (", level 2" if second else ""), "text": (two if second else head).strip(), "level": level, "of": "focus", "id": id_})
        if second:
            self.bonus(f"focus.second.{id_}", focus["second"], focus["name"], level)
            return
        self.gifts[id_] = self.bonus(f"focus.skill.{id_}", focus["skill"], focus["name"], level)
        self.bonus(f"focus.skill2.{id_}", focus["skill2"], focus["name"], level)

    # --- later levels ---

    def grow(self, level: int) -> None:
        self.points += 3 + ("educated" in self.sheet.choices.get("edges", []) or "educated" in self.sheet.choices.get("edge.5", []))
        if level in EDGE_AT:
            for e in self.need(f"edge.{level}", "Another Edge", 1, self.edge_options(level), level=level):
                self.take_edge(e, level)
                if e == "focused":
                    for f in self.need("focus.edge", "Focus from Focused", 1, self.focus_options(level), level=level):
                        self.take_focus(f, level)
        if level in FOCUS_AT:
            for f in self.need(f"focus.{level}", "Another Focus, or the next level of one", 1, self.focus_options(level), level=level):
                self.take_focus(f, level)
        self.spend(level)

    def price(self, id_: str, level: int) -> int:
        """Skill points for one step up; 0: not possible at this level."""
        kind, _, what = id_.partition(":")
        if kind == "skill" and what in CWN_SKILLS:
            to = self.skills.get(what, -1) + 1
            return max(1, COST[to] - self.credit.get(what, 0)) if to <= 4 and level >= FROM[to] else 0
        if kind == "boost" and what in SHORT:
            return COST[self.raised] if self.raised < 5 and level >= FROM[self.raised] and self.scores[what] < 18 else 0
        return 0

    def raise_(self, id_: str, price: int) -> None:
        kind, _, what = id_.partition(":")
        self.points -= price
        if kind == "skill":
            self.skills[what] = self.skills.get(what, -1) + 1
            self.credit.pop(what, None)
        else:
            self.scores[what] += 1
            self.raised += 1

    def spend(self, level: int) -> None:
        key, had = f"points.{level}", self.points
        picked, kept = self.sheet.choices.get(key, []), []
        for id_ in picked:
            price = self.price(id_, level)
            if not price or price > self.points:
                name = self.label(id_.partition(":")[2])
                self.wrong.append({"key": key, "text": f"Skill points at level {level}: {name} can't be raised" + (f"; that takes {price} points and {self.points} are left" if price else " any further yet")})
                continue
            self.raise_(id_, price)
            kept.append(id_)
        options = []
        for id_ in [*(f"skill:{s}" for s in CWN_SKILLS), *(f"boost:{a}" for a in SHORT)]:
            price, what = self.price(id_, level), id_.partition(":")[2]
            if not (price and price <= self.points) and id_ not in kept:
                continue
            now = self.skills.get(what, -1) if id_[0] == "s" else self.scores[what]
            grown = f"now {now}" if id_[0] == "b" or now >= 0 else "not learned yet"
            options.append({"id": id_, "name": self.label(what) + (" (attribute)" if id_[0] == "b" else ""), "text": f"{grown}" + (f"; the next step costs {price}" if price and price <= self.points else "")})
        more = any(self.price(o["id"], level) and self.price(o["id"], level) <= self.points for o in options)
        self.needs.append({"key": key, "name": f"Skill points at level {level}", "count": len(picked) + more, "picked": picked, "of": f"Skill points at level {level}", "level": level, "twice": True, "optional": True, "options": options, "kind": "points",
                           "text": f"{self.points} of {had} points left. What you don't spend stays for the next level."})

    # --- the rest ---

    def finish(self) -> None:
        sheet = self.sheet
        if "all-natural" in self.foci:
            count = sum(1 for at in NATURAL_AT if at <= sheet.level)
            for a in self.need("focus.natural", "All Natural: attributes that grow", count, [{"id": k, "name": n.capitalize(), "text": "The modifier grows by 1, up to +3."} for k, n in SHORT.items()], of="All Natural", twice=True):
                self.natural[a] = self.natural.get(a, 0) + 1
        programs = ("hacker" in self.edges) * 8 + ("expert-programmer" in self.foci) * (sheet.level + 2)
        self.programs: list[str] = []
        if programs:
            options = [{"id": k, "name": f"{i['name']} ({i['kind'].lower()})", "text": i["text"]} for k, i in self.pack.items.items() if i["kind"] in ("Verb", "Subject")]
            self.programs = self.need("programs", "Programs", min(programs, len(options)), options, text="A program is a Verb and a Subject together, such as Unlock and Door. You need some of each.", kind="programs")
        for key, v in sheet.overrides.items():
            if key in SHORT:
                self.scores[key] = v
            elif key == "skills":
                for s in v:
                    if (name := s.casefold()) in CWN_SKILLS:
                        self.skills[name] = max(1, self.skills.get(name, 0))
            elif key == "feats":
                for e in v:
                    if e in self.pack.edges and e not in self.edges:
                        self.edges.append(e)
                        self.features.append({"name": self.pack.edges[e]["name"], "text": self.pack.edges[e]["text"], "level": 1, "of": "edge", "id": e})
                    elif e in self.pack.foci and e not in self.foci:
                        self.foci[e] = 1
                        self.features.append({"name": self.pack.foci[e]["name"], "text": self.pack.foci[e]["text"], "level": 1, "of": "focus", "id": e})

    def modifier(self, a: str, score: int | None = None) -> int:
        value = cwn_modifier(self.scores[a] if score is None else score)
        if self.gifts.get("prodigy") == a:
            value = max(value, 3)
        return min(3, value + self.natural.get(a, 0)) if self.natural.get(a) else value

    def max_hp(self, con: int) -> int:
        sheet, extra = self.sheet, con + 2 * ("hard-to-kill" in self.edges)
        rolls = sheet.hp_rolls + [0] * (sheet.level - len(sheet.hp_rolls))
        first = 6 if sheet.tough else rolls[0] or 4
        return max(1, first + extra) + sum(max(1, (r or 4) + extra) for r in rolls[1:sheet.level])


# --- letting the app choose ---

def quick_pick(build: Build, need: dict, keep=False) -> list[str]:
    """What suits this kind of character. `keep`: picks against the rules stay."""
    kind, key = build.type, need["key"]
    legal = [o["id"] for o in need["options"]]
    out = [p for p in need["picked"] if keep or p in legal]
    if key.startswith("points."):
        return out
    likes = kind["skills"]
    if key == "edges" or key.startswith("edge.") and key[5:].isdigit():
        wanted = [*kind["edges"], "hard-to-kill", "masterful-expertise", "veterans-luck", "operators-fortune"]
    elif key.startswith("focus.") and (key[6:].isdigit() or key == "focus.edge"):
        wanted = [kind["focus"], f"{kind['focus']}:2", *(f"{f}:2" for f in build.foci), "alert", "alert:2", "specialist"]
    elif key == "focus.skill.specialist":
        wanted = [kind["focus_skill"], *likes]
    elif key == "focus.natural":
        best = sorted(SHORT, key=lambda a: -kind["attributes"][a])
        return [*out, *(best[i // 2] for i in range(need["count"]))][: need["count"]]
    elif key == "edge.prodigy":
        wanted = sorted((a for a in SHORT if a != "con"), key=lambda a: -kind["attributes"][a])
    elif key == "programs":
        wanted = ["unlock", "door", "blind", "camera", "glitch", "cyber", "analyze", "datafile", "deactivate", "sabotage", "hijack", "drone", "turret", "stun", "avatar", "machine", "sensor", "decrypt", "transmission"]
    else:
        known = lambda s: build.skills.get(s, -1)  # noqa: E731
        wanted = sorted(likes, key=lambda s: known(s) != 0) if key != "background.learned" else likes  # better one good skill than many poor ones
    if key == "skill.free" and not any(s in build.skills for s in COMBAT):
        wanted = ["shoot", *wanted]  # nobody goes out there alone without knowing which end the bullet leaves
    return [*out, *(x for x in dict.fromkeys([*wanted, *legal]) if x in legal and x not in out)][: need["count"]]


def spend_points(sheet: CwnSheet, level: int) -> None:
    """Puts the points of one level where they do the most good."""
    key = f"points.{level}"
    while True:
        build = Build(sheet)
        need = next(n for n in build.needs if n["key"] == key)
        likes = build.type["skills"]
        open_ = {o["id"] for o in need["options"] if "next step" in o["text"]}
        order = [f"skill:{s}" for s in [*likes[:2], *sorted(likes[2:], key=lambda s: build.skills.get(s, -1))]]  # the two best first, then whatever lags behind
        pick = next((x for x in order if x in open_), None)
        if not pick or need["count"] <= len(need["picked"]):
            return
        sheet.choices[key] = [*need["picked"], pick]


def fill(sheet: CwnSheet, keep=False) -> None:
    """Answers everything that is still open, in the order it comes up."""
    for _ in range(80):
        build = Build(sheet)
        need = next((n for n in build.needs if not n["optional"] and (len(n["picked"]) < n["count"] or not keep and any(p not in {o["id"] for o in n["options"]} for p in n["picked"]))), None)
        if not need:
            break
        picked = quick_pick(build, need, keep)
        if picked == need["picked"]:
            break
        sheet.choices[need["key"]] = picked
    for level in range(2, sheet.level + 1):
        if not sheet.choices.get(f"points.{level}"):
            spend_points(sheet, level)
