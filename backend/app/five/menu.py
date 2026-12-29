"""Everything a character can do right now, for the actions window and for the model that reads typed text."""
from . import items as things
from .bodies import Hero
from .build import SHORT, SKILLS, spell_option
from .dice import show, value
from .ops import Cant, potion_of
from .table import Table
from .things import steps_left

COSTS = ("action", "bonus", "reaction", "free")
BASIC = (("dodge", "Dodge", "Attacks against you have disadvantage until your next turn, and you have advantage on Dexterity saves.", "self"),
         ("dash", "Dash", "Move up to your speed again.", "self"), ("disengage", "Disengage", "Move away without giving enemies an opening.", "self"),
         ("help", "Help", "A companion has advantage on their next attack or check.", "ally"), ("hide", "Hide", "A Stealth check against 15 or the enemies' watchfulness. Unseen, you attack with advantage.", "self"),
         ("grapple", "Grapple", "Grab a creature: it can't move away. Takes one attack, and the creature makes a save instead of you rolling to hit.", "enemy"), ("shove", "Shove", "Knock a creature down. Takes one attack, and the creature makes a save instead of you rolling to hit.", "enemy"))


def menu(table: Table) -> dict:
    """{"groups": …, "pools": …, "slots": …, …}. Whatever isn't possible is listed too, with the reason."""
    hero: Hero = table.hero
    build, sheet = hero.build, hero.sheet
    table.eco = {"action": 1, "bonus": 1, "attacks": -1, "haste": 0, "slot_cast": 0, "attacked": 0, "light": ""}
    table.active = hero
    items: list[dict] = []

    def add(id_, name, cost, text="", why="", **more):
        items.append({k: v for k, v in {"id": id_, "name": name, "cost": COST.get(cost, cost), "text": text, "ready": not why, "why": why, **more}.items() if v not in (None, "", [], {})} | {"ready": not why})

    down = "unconscious" if hero.hp == 0 else ""
    env = hero.env()
    weapons = hero.weapons()
    light = [w for w in weapons.values() if w.light]
    for key, w in weapons.items():
        mod = (env[w.ability] if w.ability in env else 0) if w.bonus is None else 0
        bonus = w.bonus if w.bonus is not None else mod + (hero.pb if w.trained or w.pact or w.kind == "unarmed" else 0) + flat(table, hero, "bonus", "attack", w)
        hurt = show(w.dice, env) + (f"{mod + flat(table, hero, 'damage', 'damage', w):+d}" if w.bonus is None and mod + flat(table, hero, "damage", "damage", w) else "")
        if "d" not in hurt:  # an ordinary fist: no dice, only a number
            hurt = str(max(0, value(w.dice, env) + mod + flat(table, hero, "damage", "damage", w)))
        facts = [f"{bonus:+d} to hit, {hurt} {w.type}"]
        if w.mastery:
            facts.append(f"{table.pack.masteries[w.mastery]['name']}: {table.pack.masteries[w.mastery]['text']}")
        if not w.trained and not w.pact and w.kind == "weapon":
            facts.append("Not trained with it.")
        why = down or ("not in this form" if hero.has("no_attack") else table.unwieldy(w))
        count = max(hero.attack_count, *(m["value"] for m in hero.mods("attacks"))) if w.pact and hero.has("attacks") else hero.attack_count
        add(f"attack:{key}", w.name, "action", ". ".join(facts), why, target="enemies" if count > 1 else "enemy", kind="attack", times=count, hit=bonus, damage=hurt, riders=riders(table, w))
        if w.light and len(light) > 1 or (w.light and w.item and hero.gear[w.item][0].count > 1):
            nick = w.mastery == "nick" or any(o.mastery == "nick" for o in light)
            add(f"attack:{key}", f"Second attack: {w.name.lower()}", "free" if nick else "bonus", "After an attack with another light weapon" + ("" if hero.has("two_weapon") else "; without your ability modifier to the damage"), why, target="enemy", kind="offhand", offhand=True)
    for id_, name, text, target in BASIC:
        why = down or ("there is nobody to help" if id_ == "help" and len(table.party) < 2 else "")
        add(f"basic:{id_}", name, "action", text, why, target=target, kind="basic")
    if any("prone" in e.get("conditions", []) for e in hero.effects):
        add("basic:stand", "Get up", "free", "", down, target="self", kind="basic")
    if any((e.get("repeat") or "").startswith("check") for e in hero.effects):
        add("basic:escape", "Break free", "action", "Try to get out of what holds you.", down, target="self", kind="basic")

    for g in build.grants:
        for a in g.node.get("acts", []):
            why = down or blocked(table, a, g.path)
            if a.get("item"):
                item_action(table, a, g, why, add)
                continue
            uses = next(iter(a.get("spend", {})), "")
            add(f"do:{a['id']}", a["name"], a["cost"], describe(a, env) or g.text, why, target=a.get("target", "self"), kind="ability", of=g.name, note=g.node.get("note"),
                pool=uses, spend=a.get("spend", {}).get(uses), slot=a.get("slot"), picks=picks(table, a, g), riders=riders(table, None, flurry=True) if any(o.get("flurry") for o in a["ops"]) else None)
    for e in hero.effects:
        for a in e.get("acts", []):
            add(f"do:{e['id']}/{a['id']}", a["name"], a["cost"], describe(a, {**env, **e.get("env", {}), "rounds": e.get("age", 0)}), down, target=a.get("target", "self"), kind="ability", of=e["name"])
        if e["id"].startswith("loose:"):
            add(e["id"], f"Move {e['carried']['name'].lower()}", "bonus", "To another creature.", down, target="enemy", kind="ability", of=e["carried"]["name"])
    for key, item in hero.items.items():
        if potion_of(table.pack, item):
            add(f"item:{key}", f"Drink or give: {item.name}", "bonus", f"Restores {potion_of(table.pack, item)} hit points.", down, target="ally", kind="item", count=item.count)

    for id_, known in sorted(build.spells.items(), key=lambda k: (table.pack.spells[k[0]]["level"], table.pack.spells[k[0]]["name"])):
        spell = table.pack.spells[id_]
        if spell.get("rider"):
            continue
        why = down
        if not why and hero.clumsy:
            why = f"you are {hero.clumsy}"
        if not why and hero.has("no_spells") and not (hero.form and hero.has("beast_spells")):
            why = "no spells right now"
        paid = table.payment(hero, known, 0, known.ritual_only)
        if not why and not paid:
            why = "no spell slot left" if not known.ritual_only else "only as a ritual, outside a fight"
        if not why and spell["cost"] == "long" and table.fighting:
            why = "takes too long for a fight"
        levels = [n for n in range(max(1, spell["level"]), 10) if build.slots_left(n)] if spell["level"] and known.slots and not known.ritual_only else []
        free = known.free if known.free == "at_will" or build.left(known.free) else ""
        add(f"spell:{id_}", spell["name"], "reaction" if spell.get("on") else spell["cost"], spell_option(id_, spell)["text"], why, target=spell.get("target", "self") if spell.get("ops") else "", kind="spell", level=spell["level"],
            slots=levels, free="at will" if free == "at_will" else build.pools[free]["name"] if free else "", school=spell["school"], ritual=spell.get("ritual"), concentration=spell.get("concentration"), of=known.source,
            by=spell["by"], note=spell.get("note"), auto=bool(spell.get("on")), higher=spell.get("higher"), picks=spell_picks(table, spell), riders=[r for r in meta(table) if spell["level"] or r["id"] != "overchannel"] or None,
            many=bool(spell.get("more")))

    reactions = []
    for g in build.grants:
        for t in g.node.get("on", []):
            if t["on"] in ("hit", "hurt", "enemy_hit", "fail", "drop", "familiar_hit"):
                pool = next(iter(t.get("spend", {})), "")
                left = build.left(pool) if pool else None
                reactions.append({"id": t["id"], "name": g.name, "text": g.text, "reaction": t.get("cost") == "reaction", "pool": pool, "ready": left != 0, "off": t["id"] in sheet.auto_off})
    pools = [{"id": k, "name": p["name"], "left": build.left(k), "max": p["max"], "back": back(p) if "item" in p else "short rest" if p["short"] >= p["max"] else "one on a short rest, all on a long rest" if p["short"] else "long rest", "points": p.get("points", False)}
             for k, p in build.pools.items()]
    slots = [{"level": i + 1, "left": build.slots_left(i + 1), "max": n} for i, n in enumerate(build.slots) if n or build.slots_left(i + 1)]
    passive = [{"name": g.name, "text": g.text, "by": g.node.get("by", "app"), "note": g.node.get("note", ""), "level": g.level, "kind": g.kind} for g in build.grants if g.text]
    skills = []
    for skill in SKILLS:
        ability, parts = hero.check_mod(skill)
        skills.append({"name": skill, "ability": ability, "bonus": sum(p["value"] for p in parts), "trained": skill in build.skills, "expert": skill in build.expert})
    return {
        "actions": items, "automatic": reactions, "pools": pools, "slots": slots, "pact": build.pact, "features": passive, "skills": skills,
        "saves": [{"name": SHORT[a].capitalize(), "bonus": sum(p["value"] for p in hero.save_mod(a)), "trained": a in build.saves} for a in SHORT],
        "effects": [{"id": e["id"], "name": e["name"], "concentration": bool(e.get("conc")), "left": left_of(e, table.now)} for e in hero.effects if not e.get("hidden")],
        "speed": hero.speed(), "initiative": hero.mod("dex") + flat(table, hero, "bonus", "initiative", None), "spell_dc": table.spell_dc(hero, {}) if build.casting else None,
        "spell_attack": env["spell"] + hero.pb if build.casting else None, "inspiration": sheet.inspiration, "exhaustion": sheet.exhaustion, "temp_hp": sheet.temp_hp,
        "senses": [m["text"] for m in hero.mods("sense")], "resist": sorted(hero.resist("resist")), "immune": sorted(hero.resist("immune") | hero.immune_to()),
        "languages": build.languages, "tools": sorted(build.tools), "fighting": table.fighting, "round": table.round,
        "foes": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp, "conditions": sorted(b.conditions), "facts": lore(hero, b)} for b in table.foes],
        "attuned": {"used": len(build.attuned), "max": build.attune_limit, "left_out": [hero.items[k].name for k in build.unattuned]} if build.attuned or build.unattuned else None,
        "put_away": [i.name for i in hero.items.values() if not i.equipped and (node := things.of(table.pack, i)[1]) and not node.get("carried") and node["by"] != "story" and things.ref_of(table.pack, i) not in build.weapon_refs],
        "party": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.party],
    }


def item_action(table: Table, a: dict, g, why: str, add) -> None:
    """Something a magic item can do, or a spell in it."""
    hero, pack = table.hero, table.pack
    counted = next(iter(a["spend"]), "") or (f"item:{a['item']}" if a.get("steps") else "")
    steps = steps_left(hero.build, a) if a.get("steps") else []
    count = hero.items[a["item"]].count if a.get("consume") else None
    more = {"kind": "item" if a.get("consume") else "ability", "of": g.name, "note": a.get("note"), "pool": counted, "spend": a["spend"].get(counted), "slots": steps, "unit": "level" if a.get("casts") else "charge" if steps else "",
            "count": count, "charges": hero.build.left(counted) if counted else None}
    if id_ := a.get("casts"):
        spell = pack.spells[id_]
        if not why and a.get("scroll"):
            why = table.unread(id_)
        text = spell_option(id_, spell)["text"]
        fixed = ", ".join([*([f"difficulty {a['dc']}"] if a.get("dc") and "save" in str(spell.get("ops")) else []), *([f"{a['attack']:+d} to hit"] if a.get("attack") is not None and "spell_attack" in str(spell.get("ops")) else [])])
        add(f"do:{a['id']}", a["name"], a["cost"], f"{fixed.capitalize()}. {text}" if fixed else text, why, target="self" if a.get("self") else spell.get("target", "self") if spell.get("ops") else "", picks=spell_picks(table, spell), level=spell["level"],
            concentration=spell.get("concentration") and not a.get("free_concentration"), many=bool(spell.get("more")) and bool(steps), **{**more, "note": more["note"] or spell.get("note")})
    else:
        add(f"do:{a['id']}", a["name"], a["cost"], a.get("text") or describe(a, {**hero.env(), "slot": 1}) or g.text, why, target=a.get("target", "self"), picks=picks(table, a, g), **more)


def back(p: dict) -> str:
    if isinstance(p.get("hours"), str):
        return f"{p['hours']} hours"
    if p.get("hours"):
        days = p["hours"] / 24
        return f"{days:g} days" if days > 1 else f"{p['hours']} hours"
    return "long rest" if p.get("long") else "short rest" if p["short"] else "" if not p.get("dawn") else "dawn"


COST = {"attack": "action", "long": "action", "minute": "action", "none": "free"}


def lore(hero: Hero, foe) -> str:
    if not (hero.has("lore") and any(e["id"] == "hunters-mark" and e.get("by") == hero.id for e in foe.effects)):
        return ""
    parts = [f"{word} {', '.join(sorted(have))}" for word, have in (("resists", foe.resist("resist")), ("immune to", foe.resist("immune")), ("weak to", set(foe.info.get("vulnerable", [])))) if have]
    return "; ".join(parts) or "no resistances or weaknesses"


def left_of(e: dict, now: int) -> str:
    if e.get("rounds") is not None:
        return f"{e['rounds']} rounds" if e["rounds"] != 1 else "1 round"
    if e.get("until") is None:
        return ""
    m = max(0, e["until"] - now)
    return f"{m} minutes" if m < 120 else f"{m // 60} hours" if m < 2880 else f"{m // 1440} days" if m < 1440 * 60 else ""


def flat(table: Table, hero: Hero, kind: str, on: str, w) -> int:
    """The steady part of what is added, without dice or conditions that depend on the target."""
    total = 0
    for m in table.mods(hero, kind, {"on": on, "ability": w.ability if w else "dex", "attack": w}):
        text = str(m["value"])
        if "d" not in text.replace("dex", "") and not m.get("per") and text != "choice_score" and "weapon" in m or m.get("_item"):
            total += value(m["value"], hero.env())
        elif kind == "bonus" and "d" not in text.replace("dex", ""):
            total += value(m["value"], hero.env())
    return total


def blocked(table: Table, a: dict, path: str) -> str:
    """Why an ability can't be used now, or nothing."""
    hero = table.hero
    if hero.level < a.get("min_level", 1):
        return f"from level {a['min_level']}"
    for need in a.get("needs", []):
        if why := table.lacks(need):
            return why
    if a.get("steps") and not steps_left(hero.build, a):
        return "no charges left"
    for p, n in a.get("spend", {}).items():
        if a.get("item") and hero.build.left(p) < n:
            return f"used up; ready again after {'its rest' if not (when := back(hero.build.pools[p])) else when if when[0].isdigit() else 'a ' + when if 'rest' in when else 'the next dawn'}" if back(hero.build.pools[p]) else "used up"
        if hero.build.left(p) < n and not table.swap_for(p) and not (a.get("or_slot") and any(hero.build.slots_left(i) for i in range(1, 10))):
            return f"no {hero.build.pools[p]['name'].lower() if p in hero.build.pools else p} left"
    if a.get("slot") and not any(hero.build.slots_left(i) for i in range(1, 10)):
        return "no spell slot left"
    if a["cost"] in ("minute", "long") and table.fighting:
        return "takes too long for a fight"
    if a.get("magic") and hero.has("no_spells") and not hero.has("beast_spells"):
        return "no magic right now"
    return ""


def riders(table: Table, w, flurry=False) -> list[dict] | None:
    """Extras that can be added to an attack: smites, special strikes and so on."""
    hero, out = table.hero, []
    for g in hero.build.grants:
        for r in g.node.get("riders", []):
            if r["on"] == "cast" or (r.get("flurry") and not flurry) or (flurry and not r.get("flurry") and r.get("weapon") not in ("unarmed", "monk")) or (w and r.get("weapon") and not w.is_a(r["weapon"])) or (r.get("_item") and not (w and w.item == r["_item"])) or (w and r.get("ability") and w.ability not in r["ability"]):
                continue
            why = ""
            for p, n in r.get("spend", {}).items():
                if hero.build.left(p) < n and not table.swap_for(p):
                    why = f"no {hero.build.pools[p]['name'].lower() if p in hero.build.pools else p} left"
            for need in r.get("needs", []):
                why = why or table.lacks(need)
            if r.get("slot") and not any(hero.build.slots_left(i) for i in range(1, 10)):
                why = "no spell slot left"
            if r.get("group") == "cunning" and w and not w.is_a("finesse_or_ranged"):
                continue
            cost = ", ".join([*(paid_with(hero, p, n) for p, n in r.get("spend", {}).items()), *(["a spell slot"] if r.get("slot") else []), *(["bonus action"] if r.get("bonus") else []), *([f"{r['dice']}d6 of sneak attack"] if r.get("dice") else [])])
            out.append({"id": r["id"], "name": r["name"], "text": r.get("text") or g.text, "cost": cost, "group": r.get("group", ""), "slot": bool(r.get("slot")), "ready": not why, "why": why})
    for id_, known in hero.build.spells.items():
        spell = table.pack.spells[id_]
        if (r := spell.get("rider")) and (not w or w.is_a(r["weapon"])):
            paid = table.payment(hero, known, 0)
            levels = [n for n in range(spell["level"], 10) if hero.build.slots_left(n)]
            out.append({"id": id_, "name": spell["name"], "text": spell["text"], "cost": "bonus action and " + ("a free use" if known.free and hero.build.left(known.free) else "a spell slot"), "group": "", "slot": True, "slots": levels, "ready": bool(paid), "why": "" if paid else "no spell slot left"})
    return out or None


def paid_with(hero: Hero, p: str, n: int) -> str:
    pool = hero.build.pools.get(p, {})
    if "item" not in pool:
        return f"{n} {pool.get('name', p).lower()}"
    return ("once a day" if pool.get("dawn") else f"once until a {back(pool)}") if "." in p else f"{n} of {hero.build.left(p)} charges"


def meta(table: Table) -> list[dict]:
    hero = table.hero
    return [{"id": r["id"], "name": r["name"], "text": g.text, "cost": ", ".join(f"{n} {hero.build.pools.get(p, {}).get('name', p).lower()}" for p, n in r.get("spend", {}).items()), "group": r.get("group", ""),
             "types": r.get("picks_type"), "ready": all(hero.build.left(p) >= n for p, n in r.get("spend", {}).items()) or hero.has("free_metamagic"), "why": ""}
            for g in hero.build.grants for r in g.node.get("riders", []) if r["on"] == "cast"]


def picks(table: Table, a: dict, g) -> dict:
    """What has to be decided when using it."""
    out = {}
    if a.get("picks_form"):
        out["form"] = [{"id": f, "name": table.pack.monsters[f]["name"]} for f in g.picks.get(a["picks_form"], []) if f in table.pack.monsters]
    if a.get("picks_spell"):
        out["spell"] = spell_list(table, a["picks_spell"], table.hero.has("intervention_wish"))
    if o := next((o for o in a["ops"] if o["op"] == "option"), None):
        out["option"] = [{"id": k, "name": k} for k in o["options"]]
    if a.get("amount"):
        out["amount"] = table.hero.build.left(a["amount"])
    if a.get("picks_item"):
        out["item"] = [{"id": k, "name": i.name} for k, i in table.hero.items.items() if not (table.hero.gear.get(k) and table.hero.gear[k][1].get("armor"))]
    return out


def spell_list(table: Table, spec: str, wish=False) -> list[dict]:
    name, top = spec.split(":")
    return [{"id": k, "name": f"{s['name']} ({s['level'] or 'cantrip'})"} for k, s in table.pack.spells.items() if ((name == "any" or name in s["classes"]) and s["level"] <= int(top) and not s.get("on") and not s.get("rider")) or (wish and k == "wish")]


def spell_picks(table: Table, spell: dict) -> dict:
    out = {}
    if spell.get("types"):
        out["type"] = [{"id": t, "name": t.capitalize()} for t in spell["types"]]
    if spell.get("picks_ability"):
        out["ability"] = [{"id": a, "name": SHORT[a].capitalize()} for a in spell["picks_ability"]]
    if o := next((o for o in spell.get("ops", []) if o["op"] == "option"), None):
        out["option"] = [{"id": k, "name": k} for k in o["options"]]
    if spell.get("picks_spell"):
        out["spell"] = spell_list(table, spell["picks_spell"])
    if kind := spell.get("picks_form"):
        top = float(kind.partition(":")[2] or 99)
        beasts = kind.startswith("polymorph") and top != 20
        out["form"] = [{"id": k, "name": f"{m['name']} (challenge {m['cr']:g})"} for k, m in sorted(table.pack.monsters.items(), key=lambda x: (x[1]["cr"], x[1]["name"])) if m["cr"] <= min(top, table.hero.level) and (m["type"] == "beast" or not beasts)]
    if "find-familiar" in str(spell.get("name", "")).casefold().replace(" ", "-"):
        chain = next((g.node["familiar"] for g in table.hero.build.grants if g.node.get("familiar")), [])
        out["form"] = [{"id": k, "name": table.pack.monsters[k]["name"]} for k in [*chain, *(k for k, m in table.pack.monsters.items() if m["type"] == "beast" and m["cr"] == 0)]]
    return out


def describe(a: dict, env: dict) -> str:
    """One line made from what it does, with the character's own numbers."""
    out = []
    for o in a["ops"]:
        try:
            match o["op"]:
                case "heal":
                    out.append(f"Heals {show(o['value'], env)}")
                case "temp":
                    if env["level"] >= o.get("min_level", 1):
                        out.append(f"{show(o['value'], env)} temporary hit points")
                case "damage":
                    out.append(f"{show(o['value'], env)} {o.get('type', '')} damage" + (f", {SHORT[o['save']['ability']].capitalize()} save" + (" for half" if o.get("half") else "") if o.get("save") else ""))
                case "condition" if o.get("names"):
                    out.append(f"{', '.join(o['names']).capitalize()}" + (f", {SHORT[o['save']['ability']].capitalize()} save" if o.get("save") else ""))
        except (KeyError, Cant):
            continue
    return ". ".join(out)
