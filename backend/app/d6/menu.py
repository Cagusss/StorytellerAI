"""Everything an OpenD6 character can do right now, for the actions window and for the model that reads typed text."""
from .dice import code
from .people import alike, item_rules
from .table import MOST, Table, shown_effects

RIDERS = (("cp", "Character Point", "One more die, which can explode.", "+1D", "points", 1), ("cp2", "Two Character Points", "Two more dice, which can explode.", "+2D", "points", 2))
AUTOMATIC = (
    ("last-stand", "Withstand what would take you down", "Spends up to two Character Points when a blow would put you out of the fight."),
    ("character-points", "Turn a near miss into a success", "Spends a Character Point when a roll misses by four or less."),
    ("defend", "Always dodge as well", "Dodges in every round of a fight. It counts as an action, so everything else has one die less."),
)

# Told to the referee only: a repair is easily put under the wrong skill by its name alone.
HINTS = {
    "flight systems repair": "ships, engines, hyperdrives", "vehicle repair": "ground vehicles", "exoskeleton repair": "powered suits only", "armor repair": "worn armor", "firearms repair": "hand guns and rifles",
    "gunnery repair": "mounted guns", "personal equipment repair": "small devices",
}


def menu(table: Table) -> dict:
    hero, pack, sheet = table.hero, table.pack, table.hero.sheet
    items: list[dict] = []
    down = "" if hero.up else "unconscious"
    points, fate = sheet.character_points, sheet.fate_points
    riders = [{"id": i, "name": n, "text": t, "cost": c, "group": g, "ready": points >= need, "why": "not enough points"} for i, n, t, c, g, need in RIDERS]
    riders.append({"id": "fate", "name": "Fate Point", "text": "Doubles all your own dice this round. Weapons and gear aren't doubled.", "cost": "all your dice twice", "group": "fate", "ready": fate > 0, "why": "none left"})

    def add(id_, name, text="", why="", **more):
        items.append({k: v for k, v in {"id": id_, "name": name, "cost": "action", "text": text, "why": why, **more}.items() if v not in (None, "", [], {})} | {"ready": not why})

    less = 3 * hero.hindered
    dice = lambda s: code(max(3, hero.total(s) - less) if hero.total(s) else 0)  # noqa: E731
    for key, w in hero.weapons().items():
        rules = item_rules(pack, hero.items[w.item], hero.atlas) if w.item in hero.items else {}
        text = [f"{table.name_of(w.skill)} {dice(w.skill)}, {hero.shown(w)} damage"]
        if rules.get("range"):
            text.append(f"Range {rules['range']} meters")
        if rules.get("special"):
            text.append(rules["special"])
        if w.skill not in hero.trained and table.unskilled:
            text.append(f"Untrained: {table.unskilled} less")
        add(f"attack:{key}", w.name, ". ".join(text), down, kind="attack", target="enemy", hit=0, code=dice(w.skill), damage=hero.shown(w), times=MOST, riders=riders, count=hero.items[w.item].count if w.eaten and w.item in hero.items else None)
    basics = (
        ("dodge", "Dodge", f"{dice('dodge')}. The roll replaces the 10 it takes to hit you, if it is better.", "self"),
        ("parry", "Parry", f"{dice('melee combat')} with a weapon in hand. The roll replaces the 10 it takes to hit you, if it is better.", "self"),
        ("full-defence", "Do nothing but defend", "Your best defence and 10 on top, and no other action.", "self"),
        ("cover", "Take cover", "Shots are harder to land on you until your next turn.", "self"),
        ("aim", "Aim", "One more die for your next shot; up to three when you keep aiming.", "self"),
        ("move", "Move", "Change your place or get away.", "self"),
    )
    for id_, name, text, target in basics:
        add(f"basic:{id_}", name, text, down, kind="basic", target=target)
    if any(b.hp < b.max_hp for b in table.party):
        add("basic:tend", "Treat wounds", f"Medicine {dice('medicine')}. Harder without a medpac.", down, kind="basic", target="ally", riders=riders)
    for key, item in hero.items.items():
        rules = item_rules(pack, item, hero.atlas)
        if rules.get("kind") == "Medicine":
            add(f"item:{key}", f"Use: {item.name}", rules.get("special", ""), down, kind="item", target="ally", count=item.count, by="app")
    for id_, p in pack.powers.items():
        have = hero.total(p["skill"])
        if have < 3:
            continue
        chance = " It leaves a mark of the dark side." if p["side"] == "dark" else ""
        why = down or ("needs an energy blade in hand" if id_ == "deflect-bolts" and not any(w.energy for w in hero.weapons().values()) else "")
        by = "app" if "damage" in p["effect"] or "armour" in p["effect"] or id_ in ("battle-focus", "swift-body", "heal", "push-person", "danger-sense", "ease-pain", "great-leap", "mind-influence", "dominate", "read-feelings") else "story"
        add(f"power:{id_}", p["name"], f"{table.name_of(p['skill'])} {dice(p['skill'])} against {p['difficulty']}. {p['text']}{chance}", why, kind="power", of=table.name_of(p["skill"]), code=dice(p["skill"]), against=p["difficulty"], dark=p["side"] == "dark", by=by,
            target="enemy" if p.get("resisted_by") else "ally" if id_ in ("heal", "far-voice") else "self", riders=riders, picks={"option": [{"id": "agility", "name": "Agility"}, {"id": "strength", "name": "Strength"}]} if id_ == "swift-body" else {})
    pools = [{"id": "character", "name": "Character Points", "left": points, "max": points, "back": "", "points": True}, {"id": "fate", "name": "Fate Points", "left": fate, "max": fate, "back": "", "points": True}]
    if sheet.dark_marks:
        pools.append({"id": "dark", "name": "Fallen to the dark side" if sheet.fallen else "Dark side marks", "left": sheet.dark_marks, "max": 6, "back": "", "points": True})
    return {
        "actions": items, "automatic": [{"id": i, "name": n, "text": t, "ready": i == "defend" or points > 0, "off": i in sheet.auto_off} for i, n, t in AUTOMATIC], "pools": pools, "slots": [], "pact": False, "features": features(pack, hero),
        "skills": [{"name": s["name"], "bonus": hero.total(k), "code": dice(k), "trained": k in hero.trained, "expert": False, "attribute": s["attribute"], "hint": HINTS.get(k, "")} for k, s in pack.skills.items() if hero.total(k)],
        "saves": [{"name": a["name"], "bonus": hero.total(k), "code": dice(k), "trained": True} for k, a in pack.attributes.items() if hero.total(k)],
        "effects": shown_effects(hero), "speed": move_of(pack, hero), "initiative": hero.total("perception") + hero.quick, "initiative_code": code(hero.total("perception") + hero.quick), "spell_dc": None, "spell_attack": None, "inspiration": False, "exhaustion": 0, "temp_hp": 0,
        "senses": [], "resist": [f"{code(hero.total('strength') + hero.worn + hero.resist // 3 * 3 + hero.resist % 3)} against damage"] if not hero.body_points else [f"{code(hero.worn + hero.resist)} against damage"] if hero.worn + hero.resist else [], "immune": [], "languages": [], "tools": [],
        "fighting": table.fighting, "round": table.round, "foes": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp, "conditions": [e["name"] for e in b.effects], "facts": ""} for b in table.foes], "attuned": None,
        "put_away": [i.name for i in hero.items.values() if not i.equipped and (r := item_rules(pack, i, hero.atlas)) and (r.get("damage") and r.get("skill") not in (None, "throwing") or r.get("armor"))],
        "party": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.party], "alike": alike(pack), "check_riders": riders,
    }


def move_of(pack, hero) -> int:
    own = pack.species.get(hero.sheet.species) or hero.sheet.custom.get("species") or {}
    return own.get("move", 10) + sum(2 * r for n, r, _ in hero.traits if n == "Hypermovement")


APP = {"Skill Bonus", "Natural Armor", "Hardiness", "Fast Reactions", "Accelerated Healing", "Natural Hand-to-Hand Weapon", "Natural Ranged Weapon", "Iron Will", "Water Breathing", "Sense of Direction", "Hypermovement", "Increased Attribute"}


def features(pack, hero) -> list[dict]:
    """What is special about them. Most of it is for the narrator."""
    out = []
    by_name = {o["name"]: o for o in pack.options.values() if o["kind"] == "ability"} | {n: o for o in pack.options.values() if o["name"] == "Infravision/Ultravision" for n in ("Infravision", "Ultravision")}
    for name, rank, about in hero.traits:
        if name.startswith("None."):
            continue
        out.append({"name": f"{name}{f': {about}' if about else ''}{f' (rank {rank})' if rank else ''}", "text": by_name.get(name, {}).get("text", ""), "by": "app" if name in APP and "while" not in about else "story", "note": "", "level": 1})
    own = pack.species.get(hero.sheet.species) or hero.sheet.custom.get("species") or {}
    out += [{"name": d, "text": "", "by": "story", "note": "", "level": 1} for d in own.get("disadvantages", [])]
    for t in hero.sheet.traits:
        if (o := pack.options.get(t["id"])) and o["kind"] != "ability":
            out.append({"name": o["name"] + (f": {t['note']}" if t.get("note") else ""), "text": o["ranks"].get(str(t.get("rank", 1)), ""), "by": "story", "note": "", "level": 1})
    return out
