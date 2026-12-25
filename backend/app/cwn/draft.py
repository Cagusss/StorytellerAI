"""Making, changing and levelling a character of Cities Without Number step by step. The same functions as five/draft.py, with
the same shape of answers, so the pages can show all of them."""
from typing import Literal

from pydantic import BaseModel, Field

from ..rules import CWN_SKILLS, CwnSheet
from ..world import Item, new_id
from .build import MOST, SHORT, STANDARD, XP, Build, fill, quick_pick, spend_points
from .menu import hurts
from .pack import load
from .people import Hero
from .play import refresh, start_fresh

MONEY, LATER, WIRED = 500, 10000, 200000  # dollars: at the start; for each further level (a number of this app); for the implants of the Edge Wired
GROUPS = {"Weapon": "Weapons", "Armor": "Armor", "Gear": "Gear", "Drug": "Used up", "Cyberware": "Cyberware", "Deck": "Cyberdecks", "Verb": "Programs", "Subject": "Programs"}


class Gear(BaseModel):
    kit: Literal[0, 1] = 0  # 0: what suits the kind of character; 1: only money
    bought: dict[str, int] = {}


class Draft(BaseModel):
    sheet: CwnSheet
    gear: Gear | None = Field(default_factory=Gear)  # None: they already own `items`
    items: dict[str, Item] = {}


Sheet = CwnSheet


def quick(**choices) -> Draft:
    id_ = choices.get("class_id") or "gunhand"
    kind = load().types.get(id_)
    if not kind:
        raise ValueError(f"There is no {id_} in these rules.")
    return Draft(sheet=CwnSheet(**{"background": kind["background"], "base_from": "standard", **choices, "class_id": id_}))


def check_ids(sheet: CwnSheet) -> None:
    pack = load()
    if sheet.class_id not in pack.types:
        raise ValueError(f"There is no {sheet.class_id or 'empty choice'} in these rules.")
    if sheet.background not in pack.backgrounds and not (sheet.background == "custom" and sheet.custom.get("background")):
        raise ValueError(f"There is no {sheet.background or 'empty choice'} in these rules.")


def gear_of(sheet: CwnSheet, gear: Gear) -> tuple[dict[str, Item], int, list[str]]:
    """(items, dollars left, problems)"""
    pack, build = load(), Build(sheet)
    kind = build.type
    given = [(k, 1) for k in (kind["item"], "cranial-jack" if "hacker" in build.edges else "", "scrap-deck" if "hacker" in build.edges else "", "kit-cyberdoc" if "cyberdoc" in build.foci else "", "remote-control-unit" if "drone-pilot" in build.foci else "") if k]
    kit = [(i.partition("*")[0], int(i.partition("*")[2] or 1)) for i in pack.own["kits"].get(sheet.class_id, [])] if gear.kit == 0 else []
    cost = lambda lines: sum((pack.items[k].get("cost") or 0) * n for k, n in lines)  # noqa: E731
    money = max(0, MONEY - cost(kit)) + LATER * (sheet.level - 1)
    bought = [(k, n) for k, n in gear.bought.items() if k in pack.items and n > 0]
    chrome = cost([b for b in bought if pack.items[b[0]]["kind"] == "Cyberware"])
    money -= cost(bought) - (min(chrome, WIRED) if "wired" in build.edges else 0)
    items: dict[str, Item] = {}
    for k, n in [*given, *kit, *bought]:
        node = pack.items[k]
        if k in items:
            items[k].count += n
        else:
            program = node["kind"] in ("Verb", "Subject")
            items[k] = Item(name=("Program: " if program else "") + node["name"], count=n, description=node["text"].split("\n")[0][:200], ref=k, equipped=node["kind"] in ("Weapon", "Armor", "Cyberware") and "grenade" not in (node.get("tags") or []))
    suits = [k for k in items if pack.items[k]["kind"] == "Armor" and not pack.items[k].get("shield")]
    for k in suits[:-1]:  # one at a time; what was bought last is worn
        items[k].equipped = False
    problems = [f"Equipment: ${-money:,} more than there is"] if money < 0 else []
    return items, max(0, money), problems


def strain_problems(hero: Hero) -> list[str]:
    out = []
    if (over := hero.permanent_strain - hero.most_strain) > 0:
        out.append(f"Cyberware: {over:g} more System Strain than this body can bear")
    if "all-natural" in hero.foci and any((hero.rules[k].get("strain") or 0) > 0 for k in hero.implants.values()):
        out.append("Cyberware: All Natural rules out implants")
    return out


def score_problems(sheet: CwnSheet) -> list[str]:
    if sheet.base_from == "standard" and sheet.base and sorted(sheet.base.values(), reverse=True) != list(STANDARD):
        return [f"Attributes: use each of {', '.join(map(str, STANDARD))} once"]
    return []


def look(draft: Draft, *, pick: str = "", before: CwnSheet | None = None, anything: bool = False, keep: bool = False) -> dict:
    """`pick`: "all", or the key of one choice, to let the app choose. `before`: the sheet a level ago. `keep`: picks against the rules stay."""
    sheet = draft.sheet
    check_ids(sheet)
    if not sheet.base:
        sheet.base, sheet.base_from = dict(Build(sheet).type["attributes"]) if sheet.class_id != "custom" else Build(sheet).scores, sheet.base_from or "standard"
    if pick == "all":
        fill(sheet, keep or anything)
    elif pick.startswith("points."):
        sheet.choices.pop(pick, None)
        spend_points(sheet, int(pick.partition(".")[2]))
    elif pick and (need := next((n for n in Build(sheet).needs if n["key"] == pick), None)):
        sheet.choices[pick] = quick_pick(Build(sheet), need, keep or anything)
    items, money, wrong = gear_of(sheet, draft.gear) if draft.gear else (draft.items, 0, [])
    build, old = Build(sheet), Build(before) if before else None
    had = {n["key"]: n for n in old.needs} if old else {}
    needs = []
    for n in build.needs:
        fresh = n["key"] not in had or n["count"] > had[n["key"]]["count"]
        if old and not fresh:
            continue  # settled at an earlier level
        needs.append({**n, "change": "", "source": n["key"].split(".")[0], "new": fresh, "swaps": 0, "kept": had[n["key"]]["picked"] if n["key"] in had else []})
    copy = sheet.model_copy(deep=True)
    refresh(copy, items)
    hero = Hero("", copy, items)
    problems = [{"key": "", "text": t} for t in [*score_problems(sheet), *wrong, *strain_problems(hero)]] + build.wrong
    if old:
        problems += [{"key": n["key"], "text": f"{n['name']}: what was chosen at an earlier level stays"} for n in needs if set(n["kept"]) - set(n["picked"])]
    names = {k: s["name"] for k, s in build.pack.skills.items()}
    done = {(f["id"], f["name"]) for f in old.features} if old else set()
    return {
        "sheet": sheet.model_dump(), "needs": needs, "problems": problems, "against": against(sheet),
        "gear": {"items": [i.model_dump() for i in items.values()], "gold": money, "allowed": {}} if draft.gear else None,
        "numbers": {
            "class_name": copy.class_name, "scores": hero.scores, "bonuses": {a: hero.mod(a) for a in SHORT}, "max_hp": copy.max_hp, "armor_class": copy.armor_class, "melee_ac": copy.melee_ac, "speed": 10, "pb": 0, "initiative": hero.mod("dex"), "hit_die": 6,
            "saves": {k.capitalize(): hero.save(k) for k in ("physical", "evasion", "mental", "luck")}, "saves_need": True, "skills": {names[s]: hero.total(s) for s in CWN_SKILLS if s in hero.skills}, "ranks": {names[s]: str(n) for s, n in hero.skills.items()},
            "trained": [names[s] for s in hero.skills], "expert": [], "tools": [], "languages": [], "armor": [], "slots": [], "spells": [], "strain": [hero.permanent_strain, hero.most_strain], "trauma_target": hero.trauma_target, "soak": hero.soak_most,
            "attacks": [{"name": w.name, "hit": hero.to_hit(w), "damage": hurts(hero, w)} for w in hero.weapons().values() if w.damage != "0"],
        },
        "features": [{"name": f["name"], "text": f["text"], "level": f["level"], "of": f["of"], "by": "", "note": "", "new": bool(old) and (f["id"], f["name"]) not in done} for f in build.features],
    }


def against(sheet: CwnSheet) -> list[str]:
    """What was set by hand against the rules, for the mark on the sheet."""
    pack, out = load(), []
    for key, v in sheet.overrides.items():
        if key == "feats":
            out += [f"{(pack.edges.get(x) or pack.foci[x])['name']} added" for x in v if x in pack.edges or x in pack.foci]
        elif isinstance(v, list):
            out += [f"{x} added" for x in v]
        else:
            out.append(f"{SHORT.get(key, key).replace('_', ' ').capitalize()} set to {v}")
    return out


def finish_new(draft: Draft) -> tuple[CwnSheet, dict[str, Item], int]:
    """A character ready to play: anything still open is picked by the app."""
    look(draft, pick="all", keep=True)
    if draft.gear:
        items, money, _ = gear_of(draft.sheet, draft.gear)
        items = {new_id(): i for i in items.values()}
    else:
        items, money = draft.items, 0
    start_fresh(draft.sheet, items)
    draft.sheet.xp = max(draft.sheet.xp, XP[draft.sheet.level - 1])
    return draft.sheet, items, money


def change_sheet(old: CwnSheet, new: CwnSheet, items: dict[str, Item]) -> CwnSheet:
    """The edited character, with what is going on right now (wounds, strain, effects) kept from the old one."""
    check_ids(new)
    made, was = new.model_copy(deep=True), old.model_copy(deep=True)
    for name in ("hp", "max_hp", "temp_hp", "conditions", "used", "place", "effects", "strain", "dying", "frail", "auto_off"):
        setattr(made, name, getattr(was, name))
    made.xp = max(was.xp, XP[made.level - 1]) if made.level >= old.level else XP[made.level - 1]
    refresh(made, items)
    return made


def level_up(old: CwnSheet, new: CwnSheet, items: dict[str, Item], roll: int | None = None, anything: bool = False) -> CwnSheet:
    """One level more. `roll`: the die for hit points; None: the average."""
    if old.level >= MOST:
        raise ValueError(f"Level {MOST} is the highest there is.")
    made = old.model_copy(deep=True)
    made.level, made.choices = old.level + 1, new.choices
    if not made.class_id:  # a plain sheet only gains hit points
        made.max_hp += roll or 4
        made.hp += roll or 4
        made.xp = max(made.xp, XP[made.level - 1])
        return made
    made.hp_rolls = [*(old.hp_rolls + [0] * old.level)[: old.level], roll or 0]
    found = look(Draft(sheet=made, gear=None, items=items), before=old)["problems"]
    earlier = [p["text"] for p in look(Draft(sheet=old.model_copy(deep=True), gear=None, items=items))["problems"]]
    if (found := [p for p in found if p["text"] not in earlier]) and not anything:
        raise ValueError(found[0]["text"])
    return change_sheet(old, made, items)


def creator() -> dict:
    """Everything the character creator shows that doesn't depend on the draft."""
    pack = load()
    gets = {2: "Focus", 5: "Edge and Focus", 7: "Focus", 10: "Focus"}
    levels = [{"level": lv, "gets": [], "also": (["two Edges", "a Focus", "a background"] if lv == 1 else ["3 skill points", *([gets[lv]] if lv in gets else [])])} for lv in range(1, MOST + 1)]
    skill = lambda s: pack.skills[s]["name"] if s in pack.skills else {"any": "Any skill", "combat": "Any combat skill"}.get(s, s)  # noqa: E731
    out = {}
    for k, t in pack.types.items():
        kit = [t["item"], *pack.own["kits"].get(k, [])]
        text = ", ".join(pack.items[i.partition("*")[0]]["name"] + (f" × {i.partition('*')[2]}" if "*" in i else "") for i in kit if i)
        out[k] = {"name": t["name"], "text": t["text"], "hit_die": 6, "best": sorted(SHORT, key=lambda a: -t["attributes"][a]), "scores": t["attributes"], "background": t["background"], "saves": [], "armor": [], "casts": False, "subclasses": [], "levels": levels,
                  "edges": [pack.edges[e]["name"] for e in t["edges"]], "focus": pack.foci[t["focus"]]["name"] if t["focus"] else "",
                  "kits": [{"text": text, "gold": max(0, MONEY - sum((pack.items[i.partition("*")[0]].get("cost") or 0) * int(i.partition("*")[2] or 1) for i in kit[1:]))}, {"text": f"{pack.items[t['item']]['name']} and money" if t["item"] else "Only money", "gold": MONEY}]}
    return {
        "classes": out,
        "backgrounds": {k: {"name": b["name"], "text": b["text"], "abilities": [], "skills": [skill(b["free"])], "learning": [skill(s) for s in dict.fromkeys(b["learning"])], "feats": []} for k, b in pack.backgrounds.items()},
        "shop": [{"id": k, "name": i["name"], "cost": i["cost"], "group": GROUPS[i["kind"]], "text": facts(i)} for k, i in pack.items.items() if i.get("cost") and i["kind"] in GROUPS],
        "feats": [{"id": k, "name": f"{e['name']} ({what})", "text": "", "type": what} for what, g in (("Edge", pack.edges), ("Focus", pack.foci)) for k, e in g.items()],
        "skills": [s["name"] for s in pack.skills.values()], "xp": XP, "species": {}, "spells": [], "features": [], "magic": [], "costs": {},
    }


def facts(i: dict) -> str:
    bits = []
    if i["kind"] == "Weapon":
        tags = i.get("tags") or []
        bits = [i.get("damage") not in (None, 0, "0") and f"{i['damage']} damage", i.get("trauma_die") and f"Trauma Die {i['trauma_die']}, x{i['trauma']}", i.get("shock") and f"Shock {i['shock']} against AC {i['shock_ac']} or less", "two-handed" in tags and "Two-handed", "burst" in tags and "Can fire bursts"]
    elif i["kind"] == "Armor":
        plus = "+" if i.get("shield") else ""
        bits = [f"AC {plus}{i['ranged_ac']} against shots, {plus}{i['melee_ac']} in melee", i.get("soak") and f"Takes {i['soak']} damage in each fight", i.get("trauma_mod") and f"+{i['trauma_mod']} Trauma Target"]
    elif i["kind"] == "Cyberware":
        bits = [f"{i.get('strain') or 0:g} System Strain", i.get("trigger") and f"{i['trigger']} more each time it is used"]
    elif i["kind"] == "Deck":
        bits = [f"+{i['access']} Access"]
    elif i["kind"] in ("Verb", "Subject"):
        bits = [i["kind"], i.get("access_cost") and "1 Access"]
    return ". ".join(x for x in (*bits, "restricted" in (i.get("tags") or []) and "Restricted: illegal without a licence", (i.get("text") or "")[:260]) if x)
