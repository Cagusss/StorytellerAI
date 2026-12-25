"""Making, changing and levelling a Pathfinder character step by step. The same functions as five/draft.py, with the same
shape of answers, so the pages can show both."""
from typing import Literal

from pydantic import BaseModel, Field

from ..rules import PfSheet
from ..world import Item, new_id
from .bodies import Hero
from .build import RANKS, SAVES, SHORT, SKILLS, XP, Build, fill, option, quick_pick, spell_option
from .pack import load
from .play import refresh, start_fresh

# What a character who starts at a higher level owns, in gold pieces: the lump sums of the rules.
WEALTH = (15, 30, 75, 140, 270, 450, 720, 1100, 1600, 2300, 3200, 4500, 6400, 9300, 13500, 20000, 30000, 45000, 69000, 112000)
PACK = ("adventurers-pack",)
GROUPS = {"weapon": "Weapons", "ammo": "Weapons", "armor": "Armor", "shield": "Armor", "equipment": "Gear", "backpack": "Gear", "kit": "Gear", "consumable": "Used up"}


class Gear(BaseModel):
    kit: Literal[0, 1] = 0  # 0: what suits the class; 1: only money
    bought: dict[str, int] = {}


class Draft(BaseModel):
    sheet: PfSheet
    gear: Gear | None = Field(default_factory=Gear)  # None: they already own `items`
    items: dict[str, Item] = {}


Sheet = PfSheet


def quick(**choices) -> Draft:
    return Draft(sheet=PfSheet(**{"ancestry": "human", "background": "warrior", **choices}))


def check_ids(sheet: PfSheet) -> None:
    pack = load()
    for id_, group, custom in ((sheet.class_id, pack.classes, None), (sheet.ancestry, pack.ancestries, None), (sheet.background, pack.backgrounds, sheet.custom.get("background"))):
        if id_ not in group and not (id_ == "custom" and custom):
            raise ValueError(f"There is no {id_ or 'empty choice'} in these rules.")


def kit_of(sheet: PfSheet) -> list[tuple[str, int]]:
    """What suits the class, with armor they are trained in."""
    pack, ranks = load(), Build(sheet).ranks
    out = []
    for line in [*pack.own["kits"].get(sheet.class_id, []), *PACK]:
        id_, _, count = line.partition("*")
        if (armor := pack.items[id_].get("armor")) and armor["category"] != "unarmored" and not ranks.get(armor["category"]):
            id_ = "leather-armor" if ranks.get("light") else "explorers-clothing"
        if "shield" in id_ and "feat:shield-block" not in Build(sheet).facts and sheet.class_id == "cleric":
            continue
        out.append((id_, int(count or 1)))
    return out


def gear_of(sheet: PfSheet, gear: Gear) -> tuple[dict[str, Item], int, list[str]]:
    """(items, coins left, problems)"""
    pack = load()
    gold = WEALTH[sheet.level - 1]
    kit = kit_of(sheet) if gear.kit == 0 else []
    gold -= sum(pack.items[k]["cost"] * n for k, n in kit)
    gold = max(0, gold)  # the rules mean every class to afford what it needs
    bought = [(k, n) for k, n in gear.bought.items() if k in pack.items and n > 0]
    gold -= sum(pack.items[k]["cost"] * n for k, n in bought)
    items: dict[str, Item] = {}
    for k, n in [*kit, *bought]:
        node = pack.items[k]
        if k in items:
            items[k].count += n
        else:
            items[k] = Item(name=node["name"], count=n, description=node["text"].split("\n")[0][:200], ref=k, equipped=bool(node.get("weapon") or node.get("armor") or node.get("shield")) and node["kind"] != "consumable")
    armors = [k for k in items if pack.items[k].get("armor") and items[k].equipped]
    for k in armors[:-1]:  # one at a time; what was bought last is worn
        items[k].equipped = False
    problems = [f"Equipment: {-gold:g} gold more than there is"] if gold < 0 else []
    problems += [f"Equipment: {pack.items[k]['name']} is of level {pack.items[k]['level']}" for k, _ in bought if pack.items[k].get("level", 0) > sheet.level]
    return items, max(0, int(gold)), problems


def swaps(need: dict) -> int:
    """How many earlier picks may be replaced when a level is gained."""
    return 99 if need["change"] == "long" else 1 if need["change"] == "level" else 0


def everything(build: Build, need: dict) -> list[dict]:
    """All of a kind, whatever the rules say, for those who want to break them."""
    pack, key = build.pack, need["key"]
    if key.startswith("feat."):
        return [option(f"feat:{k}", f) for k, f in pack.feats.items()]
    if key.startswith(("spells.", "book.")):
        cantrips = key.endswith(".0")
        return [spell_option(k, s) for k, s in pack.spells.items() if ("cantrip" in s["traits"]) == cantrips]
    if key.startswith(("class.skills", "increase.", "background.skills")):
        return [{"id": s, "name": s.capitalize(), "text": ""} for s in SKILLS]
    if key == "heritage":
        return [{"id": k, "name": h["name"], "text": h["text"]} for k, h in pack.heritages.items()]
    return []


SHOWN = 420  # letters of an explanation the lists carry; the feats of a level alone would be a megabyte otherwise


def look(draft: Draft, *, pick: str = "", before: PfSheet | None = None, anything: bool = False, keep: bool = False) -> dict:
    """`pick`: "all", or the key of one choice, to let the app choose. `before`: the sheet a level ago. `keep`: picks against the rules stay."""
    sheet = draft.sheet
    check_ids(sheet)
    items, gold, wrong = gear_of(sheet, draft.gear) if draft.gear else (draft.items, 0, [])
    if pick == "all":
        fill(sheet, items, keep=keep or anything)
        if draft.gear:
            items, gold, wrong = gear_of(sheet, draft.gear)
    build = Build(sheet, items)
    if pick and pick != "all" and (need := next((n for n in build.needs if n["key"] == pick), None)):
        sheet.choices[pick] = quick_pick(build, need, keep or anything)
        build = Build(sheet, items)
    old = Build(before, items) if before else None
    had = {n["key"]: n for n in old.needs} if old else {}
    needs = []
    for n in build.needs:
        fresh = not old or n["key"] not in had or n["count"] > had[n["key"]]["count"]
        exchange = swaps(n)
        if old and not fresh and not exchange:
            continue  # settled at an earlier level
        options = build.options(n)
        if anything:
            legal = {o["id"] for o in options}
            options = options + [{**o, "off": True} for o in everything(build, n) if o["id"] not in legal]
        options = [{k: (v[:SHOWN] + "…" if k == "text" and len(v) > SHOWN else v) for k, v in o.items() if k in ("id", "name", "text", "off", "rare")} for o in options]
        grant = n["grant"]
        needs.append({"key": n["key"], "name": n["name"], "count": n["count"], "picked": n["picked"], "of": n["of"], "level": n["level"], "twice": n["twice"], "change": n["change"],
                      "optional": n["optional"], "options": options, "text": grant.text if grant else "", "kind": n["kind"], "source": n["source"] or n["key"].split(".")[0], "new": fresh, "swaps": exchange,
                      "kept": had[n["key"]]["picked"] if n["key"] in had else []})
    problems = [{"key": "", "text": t} for t in wrong] + build.problems()
    if old:
        problems += [{"key": n["key"], "text": f"{n['name']} ({n['of']}): only {n['swaps']} can change at a new level"} for n in needs if len(set(n["kept"]) - set(n["picked"])) > n["swaps"]]
    copy = sheet.model_copy(deep=True)
    refresh(copy, items)
    hero = Hero("player", "", copy, items, load())
    paths = {g.path for g in old.grants} if old else set()
    total = lambda stat: sum(p["value"] for p in hero.stat(stat))  # noqa: E731
    spells = [{"id": s, "name": build.pack.spells[s]["name"], "level": r, "of": c.name} for c in build.castings for r in range(11) for s in dict.fromkeys(c.known.get(r, []))]
    spells += [{"id": s, "name": build.pack.spells[s]["name"], "level": -1, "of": "focus"} for s in build.focus]
    return {
        "sheet": sheet.model_dump(), "needs": needs, "problems": problems, "against": against(sheet, build),
        "gear": {"items": [i.model_dump() for i in items.values()], "gold": gold, "allowed": {}} if draft.gear else None,
        "numbers": {
            "class_name": copy.class_name, "scores": build.attributes, "modifiers": True, "max_hp": copy.max_hp, "armor_class": copy.armor_class, "speed": hero.speed(), "pb": 0, "initiative": total("perception"), "hit_die": 0,
            "saves": {s.capitalize(): total(s) for s in SAVES} | {"Perception": total("perception")}, "skills": {s.capitalize() if s in SKILLS else s: total(s) for s in build.ranks if s in SKILLS or s.endswith("Lore")},
            "trained": [s.capitalize() if s in SKILLS else s for s, r in build.ranks.items() if r and (s in SKILLS or s.endswith("Lore"))], "expert": [s.capitalize() for s in SKILLS if build.ranks[s] > 1],
            "ranks": {s.capitalize() if s in SKILLS else s: RANKS[r] for s, r in build.ranks.items() if s in SKILLS or s.endswith("Lore") or s in SAVES or s == "perception"}, "tools": [], "languages": [x.replace("-", " ").capitalize() for x in ["common", *build.languages]],
            "armor": [a for a in ("light", "medium", "heavy") if build.ranks.get(a)], "slots": [sum(c.slots[r] for c in build.castings) for r in range(1, 11)], "spells": spells,
            "attacks": [{"name": w.name, "hit": sum(p["value"] for p in hero.to_hit(w, set())), "damage": f"{hero.shown(w)} {w.type}"} for w in hero.weapons().values()],
        },
        "features": [{"name": g.name, "text": g.text, "level": g.level, "of": g.kind, "by": "", "note": "", "new": bool(old) and g.path not in paths} for g in build.features if g.text],
    }


def against(sheet: PfSheet, build: Build) -> list[str]:
    """What was set by hand against the rules, for the mark on the sheet."""
    pack, out = build.pack, []
    for key, v in sheet.overrides.items():
        if group := {"spells": pack.spells, "feats": pack.feats, "features": pack.features}.get(key):
            out += [f"{group[x]['name']} added" for x in v if x in group]
        elif key == "skills":
            out += [f"{x} added" for x in v]
        else:
            out.append(f"{SHORT.get(key, key).replace('_', ' ').capitalize()} set to {v}")
    return out


def finish_new(draft: Draft) -> tuple[PfSheet, dict[str, Item], int]:
    """A character ready to play: anything still open is picked by the app."""
    look(draft, pick="all", keep=True)
    if draft.gear:
        items, gold, _ = gear_of(draft.sheet, draft.gear)
        items = {new_id(): i for i in items.values()}
    else:
        items, gold = draft.items, 0
    start_fresh(draft.sheet, items)
    return draft.sheet, items, gold


def change_sheet(old: PfSheet, new: PfSheet, items: dict[str, Item]) -> PfSheet:
    """The edited character, with what is going on right now (wounds, spent uses, effects) kept from the old one."""
    check_ids(new)
    made, was = new.model_copy(deep=True), old.model_copy(deep=True)
    for name in ("hp", "temp_hp", "conditions", "used", "effects", "dying", "hero_points", "auto_off", "xp"):
        setattr(made, name, getattr(was, name))
    made.max_hp = old.max_hp
    made.xp = max(made.xp, XP[made.level - 1]) if made.level >= old.level else XP[made.level - 1]
    refresh(made, items)
    if made.max_hp > old.max_hp and old.hp:
        made.hp = min(made.max_hp, old.hp + made.max_hp - old.max_hp)
    return made


def level_up(old: PfSheet, new: PfSheet, items: dict[str, Item], roll: int | None = None, anything: bool = False) -> PfSheet:
    """One level more. Hit points don't come from dice here."""
    if old.level >= 20:
        raise ValueError("Level 20 is the highest there is.")
    made = old.model_copy(deep=True)
    made.level, made.choices = old.level + 1, new.choices
    found = look(Draft(sheet=made, gear=None, items=items), before=old)["problems"]
    earlier = [p["text"] for p in Build(old, items).problems()]
    if (found := [p for p in found if p["text"] not in earlier]) and not anything:
        raise ValueError(found[0]["text"])
    return change_sheet(old, made, items)


def creator() -> dict:
    """Everything the character creator shows that doesn't depend on the draft."""
    pack = load()
    name = lambda link: (pack.get(link) or {"name": link})["name"]  # noqa: E731
    words = {"for": "Fortitude", "ref": "Reflex", "wil": "Will"}
    classes = {}
    for k, c in pack.classes.items():
        levels = []
        for lv in range(1, 21):
            gets = [{"name": name(f), "text": pack.get(f)["text"][:600]} for at, f in c["features"] if at == lv and pack.get(f)]
            feats = [f"{kind} feat" for kind in ("class", "ancestry", "general", "skill") if lv in c["feat_levels"].get(kind, [])] + (["skill increase"] if lv in c["feat_levels"].get("increase", []) else []) + (["four attribute boosts"] if lv in (5, 10, 15, 20) else [])
            levels.append({"level": lv, "gets": gets, "also": feats})
        kit = pack.own["kits"].get(k, [])
        classes[k] = {"name": c["name"], "text": c["text"], "rare": c.get("rarity") or "", "hit_die": c["hp"], "best": c["key"], "saves": [words[s] for s, r in c["saves"].items() if r > 1], "armor": [a for a in ("light", "medium", "heavy") if c["defenses"].get(a)],
                      "casts": bool(c["caster"]), "subclasses": [], "levels": levels,
                      "kits": [{"text": ", ".join([pack.items[i.partition("*")[0]]["name"] + (f" × {i.partition('*')[2]}" if "*" in i else "") for i in [*kit, *PACK]]), "gold": 0}, {"text": "Only money", "gold": 0}]}
    sizes = {"tiny": "Tiny", "sm": "Small", "med": "Medium", "lg": "Large"}
    return {
        "classes": classes,
        "ancestries": {k: {"name": a["name"], "text": a["text"], "rare": a.get("rarity") or "", "hp": a["hp"], "size": sizes.get(a["size"], a["size"]), "speed": a["speed"], "vision": a.get("vision") or "", "fixed": [b[0] for b in a["boosts"] if len(b) == 1],
                           "free": sum(len(b) > 1 for b in a["boosts"]), "flaws": a["flaws"], "traits": [{"id": f, "name": name(f), "text": pack.get(f)["text"][:600]} for f in a["features"] if pack.get(f)]} for k, a in pack.ancestries.items()},
        "backgrounds": {k: {"name": b["name"], "text": b["text"], "rare": b.get("rarity") or "", "abilities": next((x for x in b["boosts"] if len(x) < 6), []), "skills": [s.capitalize() for s in b["skills"]] + b["lore"], "feats": [name(f) for f in b["feats"]]} for k, b in pack.backgrounds.items()},
        "shop": [{"id": k, "name": i["name"], "cost": i["cost"], "level": i.get("level", 0), "group": GROUPS[i["kind"]], "text": facts(i)} for k, i in pack.items.items() if i["kind"] in GROUPS and i.get("cost") and i.get("rarity") not in ("rare", "unique")],
        "feats": [{"id": k, "name": f"{f['name']} ({f['category']} {f['level']})", "text": "", "type": f["category"]} for k, f in pack.feats.items()],
        "spells": [{"id": k, "name": s["name"], "level": 0 if "cantrip" in s["traits"] else s["rank"], "text": ""} for k, s in pack.spells.items()],
        "features": [{"id": k, "name": f["name"], "text": "", "of": ""} for k, f in pack.features.items()],
        "skills": [s.capitalize() for s in SKILLS], "xp": XP, "magic": [], "costs": {}, "species": {},
    }


def facts(i: dict) -> str:
    bits = []
    if w := i.get("weapon"):
        bits = [f"{w['dice']}{w['die']} {w['type']}", w["category"], *(t.replace("-", " ") for t in i["traits"])]
    elif a := i.get("armor"):
        bits = [a["category"], f"+{a['ac']} armor class, up to +{a['cap']} from Dexterity"]
    elif s := i.get("shield"):
        bits = [f"+{s['ac']} when raised, hardness {s['hardness']}, {s['hp']} hit points"]
    return ". ".join(x for x in (", ".join(bits), i["text"][:200]) if x)
