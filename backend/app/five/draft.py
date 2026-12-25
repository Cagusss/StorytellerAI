"""Making, changing and levelling a character step by step. The browser holds the draft; this says what is open,
what may be picked, what breaks the rules and what the numbers become. Nothing here changes a story."""
from pydantic import BaseModel, Field

from ..rules import FiveSheet
from ..world import Item, new_id
from .bodies import Hero
from .build import POINT_COST, SHORT, SKILLS, STANDARD, XP, Build, fill, quick_pick, starting_gear
from .pack import load
from .play import refresh, start_fresh

RARITIES = ("Common", "Uncommon", "Rare", "Very Rare", "Legendary", "Artifact")
# Above level 1: extra gold (the average of its die) and how many magic items of each rarity.
LATER = ((17, 21375, (2, 4, 3, 1)), (11, 6375, (2, 3, 1, 0)), (5, 637, (1, 1, 0, 0)), (2, 0, (1, 0, 0, 0)), (1, 0, (0, 0, 0, 0)))


class Magic(BaseModel):
    id: str
    ref: str = ""  # the weapon or armor it is, where the magic item leaves that open


class Gear(BaseModel):
    kit: int = 0
    back_kit: int = 0
    bought: dict[str, int] = {}
    magic: list[Magic] = []


class Draft(BaseModel):
    sheet: FiveSheet
    gear: Gear | None = Field(default_factory=Gear)  # None: they already own `items`
    items: dict[str, Item] = {}


Sheet = FiveSheet


def quick(**choices) -> Draft:
    return Draft(sheet=FiveSheet(**{"species": "human", "background": "soldier", **choices}))


def rarity(item: dict) -> int:
    """The lowest one it comes in."""
    text = item["rarity"].replace("Very Rare", "Very_Rare")
    found = [i for i, name in enumerate(RARITIES) if name.replace(" ", "_") in text.replace(",", " ").replace("(", " ").split()]
    return min(found, default=2)


def allowance(level: int) -> tuple[int, tuple]:
    return next((gold, magic) for start, gold, magic in LATER if level >= start)


def check_ids(sheet: FiveSheet) -> None:
    pack = load()
    for id_, group, custom in ((sheet.class_id, pack.classes, None), (sheet.species, pack.species, sheet.custom.get("species")), (sheet.background, pack.backgrounds, sheet.custom.get("background"))):
        if id_ not in group and not (id_ == "custom" and custom):
            raise ValueError(f"There is no {id_ or 'empty choice'} in these rules.")


def gear_of(sheet: FiveSheet, gear: Gear) -> tuple[dict[str, Item], int, list[str]]:
    """(items, coins left, problems)"""
    pack = load()
    problems = []
    kits, back = pack.classes[sheet.class_id]["equipment"], Build(sheet).back
    given, gold = starting_gear(sheet, pack, min(gear.kit, len(kits) - 1), min(gear.back_kit, len(back["equipment"]) - 1) if back else 0,
                                {k: n for k, n in gear.bought.items() if k in pack.equipment and n > 0})
    extra, allowed = allowance(sheet.level)
    gold += extra - sum(pack.equipment[k]["cost"] * n for k, n in gear.bought.items() if k in pack.equipment and n > 0)
    if gold < 0:
        problems.append(f"Equipment: {-gold:g} coins more than there are")
    items = {f"g{i}": Item(**g) for i, g in enumerate(given)}
    counts = [0] * len(RARITIES)
    for i, m in enumerate(gear.magic):
        id_ = f"spell-scroll:{m.ref if m.ref in pack.spells else 'bless'}" if m.id == "spell-scroll" else m.id
        found = pack.magic(id_)
        if not found or found.get("group"):
            continue
        counts[rarity(found)] += 1
        kinds = found.get("bases", [])
        ref = m.ref if m.ref in kinds else found.get("ref", "")
        name = found["name"]
        if m.ref in kinds:
            name = name.replace(name.split(" +")[0], pack.equipment[ref]["name"]) if " +" in name else f"{name} ({pack.equipment[ref]['name'].lower()})"
        items[f"m{i}"] = Item(name=name, description=found["text"][:300], ref=ref, magic=id_, equipped=not found.get("carried"))
    room = 0
    for i in range(len(RARITIES) - 1, -1, -1):  # a rarer allowance may be used for something more common
        room += (allowed[i] if i < 4 else 0) - counts[i]
        if room < 0:
            problems.append(f"Magic items: more {RARITIES[i].lower()} ones than level {sheet.level} starts with")
            break
    return items, max(0, int(gold)), problems


def score_problems(sheet: FiveSheet) -> list[str]:
    got = sorted((sheet.base.get(a, 10) for a in SHORT), reverse=True)
    if sheet.base_from == "standard" and got != sorted(STANDARD, reverse=True):
        return ["Ability scores: use each of 15, 14, 13, 12, 10 and 8 once"]
    if sheet.base_from == "points":
        if any(v not in POINT_COST for v in got):
            return ["Ability scores: with points, each is between 8 and 15"]
        if (spent := sum(POINT_COST[v] for v in got)) > 27:
            return [f"Ability scores: {spent} points spent of 27"]
    if sheet.base_from == "rolled" and got != sorted(sheet.rolled, reverse=True):
        return ["Ability scores: use each rolled number once"]
    return []


def swaps(need: dict) -> int:
    """How many earlier picks may be replaced when a level is gained."""
    if need["change"] in ("long", "short") or need["from"][0].startswith("mastery"):
        return 99
    return 1 if need["change"] == "level" or need["id"] == "cantrips" or need["from"][0].split(":")[0] in ("invocation", "metamagic") else 0


def everything(build: Build, need: dict) -> list[dict]:
    """All of a kind, whatever the rules say, for those who want to break them."""
    pack, kind = build.pack, need["from"][0].split(":")[0]
    short = lambda group: [{"id": k, "name": v["name"], "text": v.get("text", "")} for k, v in group.items()]  # noqa: E731
    from .build import beast_text, spell_option
    match kind:
        case "spell" | "book":
            cantrips = need["from"][0].endswith(":0")
            return [spell_option(k, s) for k, s in pack.spells.items() if (s["level"] == 0) == cantrips]
        case "skill":
            return [{"id": s, "name": s, "text": ""} for s in SKILLS]
        case "feat":
            return short(pack.feats)
        case "invocation":
            return short(pack.invocations)
        case "beast":
            return [{"id": k, "name": m["name"], "text": beast_text(m)} for k, m in pack.monsters.items()]
        case "mastery" | "melee_weapon":
            return [{"id": k, "name": e["name"], "text": ""} for k, e in pack.equipment.items() if e.get("weapon", {}).get("mastery")]
        case "tool" | "instrument" | "gaming" | "instrument_or_artisan":
            return [{"id": e["name"], "name": e["name"], "text": ""} for e in pack.equipment.values() if "tools" in e["kinds"]]
        case "ability":
            return [{"id": a, "name": n.capitalize(), "text": f"Now {build.scores[a]}"} for a, n in SHORT.items()]
    return []


def look(draft: Draft, *, pick: str = "", before: FiveSheet | None = None, anything: bool = False, keep: bool = False) -> dict:
    """`pick`: "all", or the key of one choice, to let the app choose. `before`: the sheet a level ago. `keep`: picks against the rules stay."""
    sheet = draft.sheet
    check_ids(sheet)
    if not sheet.base:
        sheet.base, sheet.base_from = dict(zip(load().classes[sheet.class_id]["best"], STANDARD)), "standard"
    items, gold, wrong = gear_of(sheet, draft.gear) if draft.gear else (draft.items, 0, [])
    if pick == "all":
        fill(sheet, items, keep=keep or anything)
    build = Build(sheet, items)
    if pick and pick != "all":
        if need := next((n for n in build.needs if n["key"] == pick), None):
            sheet.choices[pick] = quick_pick(build, need, keep or anything)
            build = Build(sheet, items)
    old = Build(before, items) if before else None
    had = {n["key"]: n for n in old.needs} if old else {}
    needs = []
    for n in build.needs:
        options = build.options(n)
        if anything:
            legal = {o["id"] for o in options}
            options += [{**o, "off": True} for o in everything(build, n) if o["id"] not in legal]
        kept = had[n["key"]]["picked"] if n["key"] in had else []
        fresh = not old or n["key"] not in had or n["count"] > had[n["key"]]["count"]
        needs.append({k: n[k] for k in ("key", "name", "count", "picked", "of", "level", "twice", "change")}
                     | {"options": options, "text": n["grant"].text if n["grant"].kind not in ("class", "spells") else "", "kind": n["grant"].kind,
                        "source": n["from"][0].split(":")[0], "new": fresh, "swaps": swaps(n), "kept": kept})
    problems = [{"key": "", "text": t} for t in [*score_problems(sheet), *wrong]] + build.problems()
    if old:
        problems += [{"key": n["key"], "text": f"{n['name']} ({n['of']}): only {n['swaps'] or 'new ones, not earlier picks,'} can change at a new level"}
                     for n in needs if len(set(n["kept"]) - set(n["picked"])) > n["swaps"]]
    copy = sheet.model_copy(deep=True)
    refresh(copy, items)
    hero = Hero("player", "", copy, items, load())
    paths = {g.path for g in old.grants} if old else set()
    return {
        "sheet": sheet.model_dump(), "needs": needs, "problems": problems, "against": against(sheet, build),
        "gear": {"items": [i.model_dump() for i in items.values()], "gold": gold, "allowed": dict(zip(RARITIES, allowance(sheet.level)[1]))} if draft.gear else None,
        "numbers": {
            "class_name": copy.class_name, "scores": build.scores, "max_hp": copy.max_hp, "armor_class": copy.armor_class, "speed": hero.speed(), "pb": build.pb, "initiative": hero.mod("dex"),
            "hit_die": build.cls["hit_die"], "saves": {a: sum(b["value"] for b in hero.save_mod(a)) for a in SHORT}, "skills": {s: sum(b["value"] for b in hero.check_mod(s)[1]) for s in SKILLS},
            "trained": sorted(build.skills), "expert": sorted(build.expert), "tools": sorted(build.tools), "languages": build.languages, "armor": sorted(build.armor),
            "slots": build.slots, "spells": [{"id": k.id, "name": build.pack.spells[k.id]["name"], "level": build.pack.spells[k.id]["level"], "of": k.source} for k in build.spells.values()],
        },
        "features": [{"name": g.name, "text": g.text, "level": g.level, "of": g.kind, "by": g.node.get("by", ""), "note": g.node.get("note", ""), "new": bool(old) and g.path not in paths}
                     for g in build.grants if g.text],
    }


def against(sheet: FiveSheet, build: Build) -> list[str]:
    """What was set by hand against the rules, for the mark on the sheet."""
    pack, out = build.pack, []
    for key, v in sheet.overrides.items():
        group = {"spells": pack.spells, "feats": pack.feats, "features": pack.features}.get(key)
        if group is not None:
            out += [f"{group[x]['name']} added" for x in v if x in group]
        elif key == "skills":
            out += [f"{x} added" for x in v]
        else:
            out.append(f"{SHORT.get(key, key).replace('_', ' ').capitalize()} set to {v}")
    return out


def finish_new(draft: Draft) -> tuple[FiveSheet, dict[str, Item], int]:
    """A character ready to play: anything still open is picked by the app."""
    look(draft, pick="all", keep=True)
    if draft.gear:
        items, gold, _ = gear_of(draft.sheet, draft.gear)
        items = {new_id(): i for i in items.values()}
    else:
        items, gold = draft.items, 0
    start_fresh(draft.sheet, items)
    return draft.sheet, items, gold


def change_sheet(old: FiveSheet, new: FiveSheet, items: dict[str, Item]) -> FiveSheet:
    """The edited character, with what is going on right now (wounds, spent uses, effects) kept from the old one."""
    check_ids(new)
    made = new.model_copy(deep=True)
    for name in ("hp", "temp_hp", "conditions", "used", "slots_used", "effects", "death_successes", "death_failures", "exhaustion", "inspiration", "auto_off", "xp"):
        setattr(made, name, getattr(old.model_copy(deep=True), name))
    made.max_hp = old.max_hp
    made.hit_dice = max(0, min(made.level, old.hit_dice + made.level - old.level))
    made.xp = max(made.xp, XP[made.level - 1]) if made.level >= old.level else XP[made.level - 1]
    refresh(made, items)
    if made.max_hp > old.max_hp and old.hp:
        made.hp = min(made.max_hp, old.hp + made.max_hp - old.max_hp)
    return made


def level_up(old: FiveSheet, new: FiveSheet, items: dict[str, Item], roll: int | None, anything: bool = False) -> FiveSheet:
    """One level more. `roll`: what the hit die showed; None: the fixed value."""
    if old.level >= 20:
        raise ValueError("Level 20 is the highest there is.")
    made = old.model_copy(deep=True)
    made.level, made.choices = old.level + 1, new.choices
    if roll is not None or old.hp_rolls:
        usual = load().classes[old.class_id]["hit_die"] // 2 + 1
        rolls = [*old.hp_rolls, *[usual] * (old.level - 1 - len(old.hp_rolls))][:old.level - 1]
        made.hp_rolls = [*rolls, roll if roll is not None else usual]
    found = look(Draft(sheet=made, gear=None, items=items), before=old)["problems"]
    earlier = score_problems(old) + [p["text"] for p in Build(old, items).problems()]
    if (found := [p for p in found if p["text"] not in earlier]) and not anything:
        raise ValueError(found[0]["text"])
    return change_sheet(old, made, items)


def creator(pack=None) -> dict:
    """Everything the character creator shows that doesn't depend on the draft."""
    pack = pack or load()
    name = lambda id_: pack.equipment[id_]["name"]  # noqa: E731
    kits = lambda bundles: [{"text": ", ".join(f"{name(i)} × {n}" if n > 1 else name(i) for i, n in b["items"]) or "Only money", "gold": b["gold"]} for b in bundles]  # noqa: E731
    return {
        "classes": {k: {"name": c["name"], "text": c["text"], "hit_die": c["hit_die"], "best": c["best"], "saves": c["saves"], "armor": [*c["armor"], *(["shields"] if c["shields"] else [])],
                        "kits": kits(c["equipment"]), "casts": bool(c.get("spell")),
                        "subclasses": [{"name": pack.subclasses[s]["name"], "text": pack.subclasses[s]["text"]} for s in c["subclasses"]],
                        "levels": [{"level": lv, "gets": [{"name": pack.features[f]["name"], "text": pack.features[f]["text"]} for f in c["table"][str(lv)]["features"]]} for lv in range(1, 21)]}
                    for k, c in pack.classes.items()},
        "species": {k: {"name": s["name"], "size": s["size"], "speed": s["speed"], "traits": [{"id": f"{k}/{t['id']}", "name": t["name"], "text": t["text"]} for t in s["traits"]]} for k, s in pack.species.items()},
        "backgrounds": {k: {"name": b["name"], "abilities": b["abilities"], "skills": b["skills"], "tools": b["tools"], "feat": pack.feats[b["feat"]]["name"], "feat_text": pack.feats[b["feat"]]["text"],
                            "kits": kits(b["equipment"])} for k, b in pack.backgrounds.items()},
        "shop": [{"id": k, "name": e["name"], "cost": e["cost"], "group": "Weapons" if e.get("weapon") else "Armor" if e.get("armor") else "Tools" if "tools" in e["kinds"] else "Gear", "text": facts(e)} for k, e in pack.equipment.items()],
        "magic": [{"id": k, "name": i["name"], "rarity": RARITIES[rarity(i)], "text": i["text"], "by": i.get("by", ""),
                   "bases": [{"id": b, "name": name(b)} for b in i.get("bases", [])] if len(i.get("bases", [])) > 1 else []} for k, i in pack.items.items() if not i.get("group")]
        + [{"id": "spell-scroll", "name": "Spell Scroll", "rarity": "By its spell", "text": pack.items["spell-scroll"]["text"], "by": "app",
            "bases": [{"id": k, "name": f"{s['name']} ({'cantrip' if not s['level'] else 'level ' + str(s['level'])})"} for k, s in sorted(pack.spells.items(), key=lambda s: s[1]["name"])]}],
        "feats": [{"id": k, "name": f["name"], "text": f["text"], "type": f["type"]} for k, f in pack.feats.items()],
        "spells": [{"id": k, "name": s["name"], "level": s["level"], "text": s["text"]} for k, s in pack.spells.items()],
        "features": [{"id": f, "name": pack.features[f]["name"], "text": pack.features[f]["text"], "of": c["name"]} for c in pack.classes.values() for f in dict.fromkeys(f for lv in range(1, 21) for f in c["table"][str(lv)]["features"])
                     if not f.endswith("-subclass")],
        "skills": list(SKILLS), "xp": XP, "costs": POINT_COST,
    }


def facts(e: dict) -> str:
    if w := e.get("weapon"):
        return ", ".join([f"{w['dice']} {w['type']}", *w.get("props", [])])
    if a := e.get("armor"):
        return f"+{a['base']} armor" if a["kind"] == "shield" else f"{a['kind']}, armor {a['base']}" + (" plus Dexterity" if a["dex"] else "")
    return e.get("text", "")[:200]
