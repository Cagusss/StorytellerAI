"""Making and changing an OpenD6 character, and improving one with Character Points. The same functions as five/draft.py."""
from pydantic import BaseModel, Field

from ..rules import D6Sheet
from ..world import Item, new_id
from .dice import code
from .menu import features, move_of
from .pack import load
from .people import ATTRIBUTES, Hero
from .play import refresh, start_fresh

BUDGET, MOST_DISADVANTAGES = {"attributes": 54, "skills": 21, "most": 9}, 10  # in pips; "most" is what one skill may be raised by
START = {"character_points": 5, "fate_points": 1, "dark_marks": 0, "fallen": False}
GROUPS = {"Weapon": "Weapons", "Armour": "Armor", "Gear": "Gear", "Tool": "Tools", "Medicine": "Used up"}


class Gear(BaseModel):
    kit: int = 0  # 0: what the career brings; 1: only money
    bought: dict[str, int] = {}


class Draft(BaseModel):
    sheet: D6Sheet
    gear: Gear | None = Field(default_factory=Gear)  # None: they already own `items`
    items: dict[str, Item] = {}


Sheet = D6Sheet


def quick(**choices) -> Draft:
    """A career with its dice, moved to fit the species."""
    pack = load()
    career = pack.careers.get(id_ := choices.get("class_id") or "smuggler")
    if not career:
        raise ValueError(f"There is no {id_} in these rules.")
    sheet = D6Sheet(**{"species": "human", **choices, "attributes": dict(career["attributes"]), "skills": dict(career["skills"]), "traits": []})
    fit(sheet)
    return Draft(sheet=sheet)


def limits(sheet: D6Sheet) -> dict[str, list[int]]:
    own = load().species.get(sheet.species) or sheet.custom.get("species") or {}
    return {a: own.get("limits", {}).get(a, [0, 15] if a == "metaphysics" else [3, 15]) for a in ATTRIBUTES}


def fit(sheet: D6Sheet) -> None:
    """Moves dice between attributes until the species allows them, the total staying the same."""
    ends = limits(sheet)
    total = sum(sheet.attributes.get(a, 0) for a in ATTRIBUTES)
    for a in ATTRIBUTES:
        low, high = ends[a]
        sheet.attributes[a] = max(low, min(high, sheet.attributes.get(a, 0)))
    while (off := total - sum(sheet.attributes.values())):
        step = 1 if off > 0 else -1
        room = [a for a in ATTRIBUTES if a != "metaphysics" and ends[a][0] <= sheet.attributes[a] + step <= ends[a][1]]
        if not room:
            break
        # Up where it is lowest, down where it is highest.
        sheet.attributes[(min if step > 0 else max)(room, key=lambda a: sheet.attributes[a])] += step


def check_ids(sheet: D6Sheet) -> None:
    pack = load()
    if sheet.class_id and sheet.class_id not in pack.careers:
        raise ValueError(f"There is no {sheet.class_id} in these rules.")
    if sheet.species and sheet.species not in pack.species and not (sheet.species == "custom" and sheet.custom.get("species")):
        raise ValueError(f"There is no {sheet.species} in these rules.")
    if any(t.get("id") not in pack.options for t in sheet.traits) or any(s not in pack.skills for s in sheet.skills) or any(a not in pack.attributes for a in sheet.attributes):
        raise ValueError("There is something on this character that these rules don't know.")


def worth(trait: dict) -> int:
    """What a trait costs in skill dice; disadvantages bring some."""
    o, rank = load().options[trait["id"]], int(trait.get("rank") or 1)
    return o["cost"] * rank if o["kind"] == "ability" else rank if o["kind"] == "advantage" else -rank


def gear_of(sheet: D6Sheet, gear: Gear) -> tuple[dict[str, Item], int, list[str]]:
    """(items, credits left, problems)"""
    pack = load()
    career = pack.careers.get(sheet.class_id) or pack.careers["custom"]
    money = career["credits"] if gear.kit == 0 else career["credits"] + 1000
    items: dict[str, Item] = {}
    lines = [(g.get("id", ""), g.get("name", ""), g.get("note", ""), 1) for g in career["gear"]] if gear.kit == 0 else []
    for id_, n in gear.bought.items():
        if n > 0 and pack.items.get(id_, {}).get("cost"):
            lines.append((id_, "", "", n))
            money -= pack.items[id_]["cost"] * n
    for id_, name, note, n in lines:
        node = pack.items.get(id_) or pack.items.get(pack.find_item(name)) or {}
        id_ = id_ if id_ in pack.items else pack.find_item(name) if node else id_
        key = id_ or name
        if key in items:
            items[key].count += n
            continue
        items[key] = Item(name=node.get("name") or name or id_.replace("-", " ").capitalize(), count=n, description=". ".join(x for x in (note[:1].upper() + note[1:], node.get("special", "")) if x), ref=id_ if node else "", equipped=node.get("kind") in ("Weapon", "Armour"))
    armors = [k for k, i in items.items() if pack.items.get(i.ref, {}).get("armor")]
    for k in armors[:-1]:
        items[k].equipped = False
    return items, max(0, money), [f"Equipment: {-money} credits more than there are"] if money < 0 else []


def budget(sheet: D6Sheet) -> dict[str, int]:
    """What a new character may hand out. Some careers begin with more, such as a master of the Force."""
    return load().careers.get(sheet.class_id, {}).get("budget", BUDGET)


def left(sheet: D6Sheet) -> dict[str, int]:
    """Pips still to hand out, for a new character."""
    whole = budget(sheet)
    return {"attributes": whole["attributes"] - sum(sheet.attributes.values()), "skills": whole["skills"] - 3 * sum(map(worth, sheet.traits)) - sum(sheet.skills.values())}


def fill(sheet: D6Sheet) -> None:
    """Spends what is still open: on the lowest attributes, then on the skills that were raised already."""
    ends, pack, most = limits(sheet), load(), budget(sheet)["most"]
    while left(sheet)["attributes"] > 0 and (room := [a for a in ATTRIBUTES if a != "metaphysics" and sheet.attributes.get(a, 0) < ends[a][1]]):
        low = min(room, key=lambda a: sheet.attributes.get(a, 0))
        sheet.attributes[low] = sheet.attributes.get(low, 0) + 1
    if not sheet.skills:
        sheet.skills = dict.fromkeys(("dodge", "firearms", "search", "persuasion", "streetwise"), 0)
    while left(sheet)["skills"] > 0:
        room = [s for s in sheet.skills if sheet.skills[s] < most] or [s for s in pack.skills if s not in sheet.skills and pack.skills[s]["attribute"] != "metaphysics"][:1]
        low = min(room, key=lambda s: sheet.skills.get(s, 0))
        sheet.skills[low] = sheet.skills.get(low, 0) + 1


def amount(pips: int) -> str:
    return code(pips) if pips > 2 else f"+{pips}"


def problems_of(sheet: D6Sheet) -> list[dict]:
    pack, ends, open_, most = load(), limits(sheet), left(sheet), budget(sheet)["most"]
    out = []
    for what, key in (("attributes", "Attributes"), ("skills", "Skills")):
        if open_[what] > 0:
            out.append({"key": what, "text": f"{key}: {amount(open_[what])} left", "missing": open_[what]})
        elif open_[what] < 0:
            out.append({"key": what, "text": f"{key}: {amount(-open_[what])} more than there is"})
    for a, n in sheet.attributes.items():
        if not ends[a][0] <= n <= ends[a][1]:
            out.append({"key": "attributes", "text": f"{pack.attributes[a]['name']}: this species has {code(ends[a][0])} to {code(ends[a][1])}"})
    out += [{"key": "skills", "text": f"{pack.skills[s]['name']}: a new character adds at most {code(most)}"} for s, n in sheet.skills.items() if n > most]
    out += [{"key": "skills", "text": f"{pack.skills[s]['name']} needs at least 1D in the Force"} for s, n in sheet.skills.items() if n and pack.skills[s]["attribute"] == "metaphysics" and sheet.attributes.get("metaphysics", 0) < 3]
    if (bad := sum(-worth(t) for t in sheet.traits if worth(t) < 0)) > MOST_DISADVANTAGES:
        out.append({"key": "traits", "text": f"Disadvantages bring at most {MOST_DISADVANTAGES} dice, and these bring {bad}"})
    return out


def look(draft: Draft, *, pick: str = "", before: D6Sheet | None = None, anything: bool = False, keep: bool = False) -> dict:
    sheet, pack = draft.sheet, load()
    check_ids(sheet)
    sheet.attributes = {a: sheet.attributes.get(a, 0) for a in ATTRIBUTES}
    sheet.skills = {s: n for s, n in sheet.skills.items() if n > 0}
    new = draft.gear is not None and not sheet.earned
    if pick == "fit":  # a career was just chosen
        fit(sheet)
    if pick == "all" and new:
        fill(sheet)
    items, money, wrong = gear_of(sheet, draft.gear) if draft.gear else (draft.items, 0, [])
    problems = problems_of(sheet) if new else []
    copy = sheet.model_copy(deep=True)
    refresh(copy, items)
    hero = Hero("", copy, items, pack)
    return {
        "sheet": sheet.model_dump(), "needs": [], "problems": [{"key": "", "text": t} for t in wrong] + problems, "against": sorted({p["text"] for p in problems if not p.get("missing")}),
        "gear": {"items": [i.model_dump() for i in items.values()], "gold": money, "allowed": {}} if draft.gear else None, "left": left(sheet) if new else None,
        "numbers": {
            "class_name": copy.class_name, "scores": {a: hero.total(a) for a in ATTRIBUTES}, "dice": True, "max_hp": copy.max_hp, "armor_class": 10, "speed": move_of(pack, hero), "pb": 0, "initiative": hero.total("perception") + hero.quick, "hit_die": 0,
            "saves": {}, "skills": {pack.skills[s]["name"]: hero.total(s) for s in hero.totals}, "trained": [pack.skills[s]["name"] for s in hero.totals], "expert": [], "tools": [], "languages": [], "slots": [], "spells": [],
            "limits": limits(sheet), "resist": code(hero.total("strength") + hero.worn + hero.resist), "strength_damage": code(hero.strength_damage),
            "attacks": [{"name": w.name, "hit": 0, "code": code(hero.total(w.skill)), "damage": hero.shown(w)} for w in hero.weapons().values()],
        },
        "features": [{**f, "of": "", "new": False} for f in features(pack, hero)],
    }


def finish_new(draft: Draft) -> tuple[D6Sheet, dict[str, Item], int]:
    """A character ready to play: anything still open is spent by the app."""
    look(draft, pick="all", keep=True)
    if draft.gear:
        items, money, _ = gear_of(draft.sheet, draft.gear)
        items = {new_id(): i for i in items.values()}
    else:
        items, money = draft.items, 0
    draft.sheet.class_id = draft.sheet.class_id or "custom"
    if draft.gear and not draft.sheet.earned:
        for name, value in (START | load().careers[draft.sheet.class_id].get("start", {})).items():
            setattr(draft.sheet, name, value)
    start_fresh(draft.sheet, items)
    return draft.sheet, items, money


def change_sheet(old: D6Sheet, new: D6Sheet, items: dict[str, Item]) -> D6Sheet:
    """The edited character, with what is going on right now kept from the old one."""
    check_ids(new)
    made, was = new.model_copy(deep=True), old.model_copy(deep=True)
    for name in ("hp", "max_hp", "temp_hp", "conditions", "used", "effects", "dying", "wound", "auto_off", "improved", "character_points", "fate_points", "dark_marks", "fallen"):
        setattr(made, name, getattr(was, name))
    refresh(made, items)
    return made


# --- improving ---

def price(sheet: D6Sheet, what: str, teacher: bool = False) -> int:
    """Character Points for one pip more of a skill or attribute."""
    pack = load()
    if what in pack.attributes:
        have = sheet.attributes.get(what, 0)
        if what == "metaphysics" and have < 3:
            return 20  # opens the Force, with its first whole die
        return 10 * (have // 3)
    home = pack.skills[what]["attribute"]
    cost = max(1, (sheet.attributes.get(home, 0) + sheet.skills.get(what, 0)) // 3)
    return cost * (1 if home != "metaphysics" else 2 if teacher else 4)


def prices(sheet: D6Sheet, teacher: bool = False) -> list[dict]:
    """The improve window."""
    pack, out = load(), []
    for k, a in pack.attributes.items():
        have = sheet.attributes.get(k, 0)
        out.append({"id": k, "name": a["name"], "attribute": "", "now": code(have), "next": code(3 if k == "metaphysics" and have < 3 else have + 1), "cost": price(sheet, k), "done": k in sheet.improved, "trained": True})
    for k, s in pack.skills.items():
        have = sheet.attributes.get(s["attribute"], 0) + sheet.skills.get(k, 0)
        if s["attribute"] != "metaphysics" or sheet.attributes.get("metaphysics", 0) >= 3:
            out.append({"id": k, "name": s["name"], "attribute": s["attribute"], "now": code(have), "next": code(have + 1), "cost": price(sheet, k, teacher), "done": k in sheet.improved, "trained": bool(sheet.skills.get(k))})
    return out


def improve(sheet: D6Sheet, picked: list[str], items: dict[str, Item], teacher: bool = False, anything: bool = False) -> D6Sheet:
    """One pip more for each of these. Every one can grow once between two finished quests."""
    pack, made = load(), sheet.model_copy(deep=True)
    if not picked:
        raise ValueError("Pick something to improve.")
    for what in picked:
        if what == "atone":  # the way back from the dark side, once the story has shown it
            if not made.dark_marks or made.character_points < 5:
                raise ValueError("Atoning takes a mark to lose and 5 Character Points.")
            made.dark_marks, made.character_points = made.dark_marks - 1, made.character_points - 5
            made.fallen = made.fallen and made.dark_marks > 0
            continue
        if what not in pack.skills and what not in pack.attributes:
            raise ValueError("There is no such skill.")
        name = (pack.skills.get(what) or pack.attributes.get(what))["name"]
        if what in made.improved and not anything:
            raise ValueError(f"{name} has grown already. It can grow again after your next finished quest.")
        cost = price(made, what, teacher)
        if cost > made.character_points and not anything:
            raise ValueError(f"{name} costs {cost} Character Points, and there are {made.character_points}.")
        paid = min(cost, made.character_points)
        made.character_points -= paid
        made.earned += cost
        if what in pack.attributes:
            have = made.attributes.get(what, 0)
            made.attributes[what] = 3 if what == "metaphysics" and have < 3 else have + 1
        else:
            made.skills[what] = made.skills.get(what, 0) + 1
        made.improved.append(what)
    refresh(made, items)
    return made


def creator() -> dict:
    """Everything the character creator shows that doesn't depend on the draft."""
    pack = load()
    codes = lambda group: {k: code(v) for k, v in group.items()}  # noqa: E731
    return {
        "classes": {k: {"name": c["name"], "text": c["text"], "hit_die": 0, "best": [], "saves": [], "armor": [], "casts": False, "subclasses": [], "levels": [], "attributes": c["attributes"], "skills": c["skills"], "codes": codes(c["attributes"]), "most_added": c.get("budget", BUDGET)["most"],
                        "kits": [{"text": ", ".join(pack.items.get(g.get("id", ""), {}).get("name") or g.get("name") or g["id"].replace("-", " ").capitalize() for g in c["gear"]) or "Nothing", "gold": c["credits"]}, {"text": "Only money", "gold": c["credits"] + 1000}]} for k, c in pack.careers.items()},
        "species": {k: {"name": s["name"], "size": "", "speed": s["move"], "limits": s["limits"], "abilities": s["abilities"], "disadvantages": s["disadvantages"], "traits": []} for k, s in pack.species.items()},
        "backgrounds": {},
        "shop": [{"id": k, "name": i["name"], "cost": i["cost"], "group": GROUPS[i["kind"]], "text": facts(i)} for k, i in pack.items.items() if i.get("cost") and i["kind"] in GROUPS],
        "attributes": pack.attributes, "skill_list": pack.skills,
        "options": [{"id": k, "name": o["name"], "kind": o["kind"], "cost": o.get("cost", 1), "ranks": [int(r) for r in o["ranks"]] or [1, 2, 3, 4], "many": o["many"], "text": o["text"] or "\n\n".join(f"Rank {r}: {t}" for r, t in o["ranks"].items())} for k, o in pack.options.items()],
        "powers": [{"id": k, "name": p["name"], "skill": p["skill"], "difficulty": p["difficulty"], "side": p["side"], "text": p["text"]} for k, p in pack.powers.items()],
        "magic": [], "feats": [], "spells": [], "features": [], "skills": [s["name"] for s in pack.skills.values()], "xp": [], "costs": {},
    }


def facts(i: dict) -> str:
    return ". ".join(x for x in (i.get("damage") and f"{i['damage']} damage", i.get("skill") and f"Uses {i['skill']}", i.get("armor") and f"+{code(i['armor'])} armor", i.get("range") and f"Range {i['range']} meters", i.get("special"), "illegal" in str(i.get("value", "")).casefold() and "Illegal", i.get("text")) if x)
