"""Everything a Pathfinder character can do right now, for the actions window and for the model that reads typed text."""
from .bodies import Hero, known
from .build import SAVES, SKILLS, handled, spell_option
from .ops import Game, brief, healing_of, heightened, spell_kind
from .table import MANEUVERS, Cant, cost_of, shown
from .values import show

COST = {0: "free", 1: "1", 2: "2", 3: "3", 9: "long"}
# Reactions and rescues the app uses by itself: what the character needs for it, and the words for it.
AUTOMATIC = (
    ("reactive-strike", "action:reactive-strike", "Reactive Strike", "Strikes an enemy at arm's length who shoots or casts a spell.", True),
    ("shield-block", "feat:shield-block", "Shield Block", "A raised shield takes part of a blow.", True),
    ("champions-reaction", "feature:champions-reaction-any", "Champion's reaction", "Protects a companion who is hurt, and answers the attacker.", True),
    ("nimble-dodge", "feat:nimble-dodge", "Nimble Dodge", "+2 to armor class against one attack each round.", True),
    ("reactive-shield", "feat:reactive-shield", "Reactive Shield", "Raises the shield when an attack comes.", True),
    ("hero-points", "", "Hero points", "Rolls again after a critical failure, and keeps you alive when you should die.", False),
    ("leftover", "", "Use what is left of the turn", "When you attack and have actions left, you strike once more or raise your shield.", False),
)


def menu(table: Game) -> dict:
    hero: Hero = table.hero
    build, sheet, pack = hero.build, hero.sheet, table.pack
    table.active, table.left, table.struck = hero, 3 + bool(hero.cond("quickened")) - hero.cond("slowed"), 0
    items: list[dict] = []

    def add(id_, name, cost, text="", why="", **more):
        items.append({k: v for k, v in {"id": id_, "name": name, "cost": cost, "text": text, "why": why, **more}.items() if v not in (None, "", [], {})} | {"ready": not why})

    down = "unconscious" if hero.hp == 0 else ""
    facts = hero.facts()
    for key, w in hero.weapons().items():
        hit = sum(p["value"] for p in hero.to_hit(w, facts))
        hurt = hero.shown(w)
        text = [f"{hit:+d} to hit, {hurt} {w.type}"]
        if traits := [t.replace("-", " ") for t in w.traits if t not in ("unarmed", "magical", "consumable", "alchemical")]:
            text.append(", ".join(traits).capitalize())
        if w.reload:
            text.append(f"Takes {w.reload} action{'s' if w.reload > 1 else ''} to reload")
        if not hero.rank_with(w):
            text.append("Not trained with it")
        left = hero.vials - sheet.used.get(w.pool, 0) if w.pool else hero.items[w.item].count if w.eats and w.item in hero.items else None
        add(f"attack:{key}", w.name, "1", ". ".join(text), down or ("none left" if left == 0 else ""), target="enemies", kind="attack", times=3, hit=hit, damage=hurt, count=left)

    if hero.shield:
        add("basic:raise-shield", "Raise shield", "1", f"+{hero.shield[1]['shield']['ac']} to armor class until your next turn. The shield can take {hero.shield_left} more damage.", down or ("" if hero.shield_left else "the shield is broken"), target="self", kind="basic")
    basics = [("hide", "Hide", "A Stealth check against the enemies' attention. Unseen, you catch them off guard.", "self"), ("cover", "Take cover", "+2 to armor class and Reflex until your next turn.", "self"), ("move", "Move", "Change your place or get away.", "self")]
    if len(table.party) > 1:
        basics.append(("aid", "Help", "A companion has a bonus to the next check or attack.", "ally"))
    if hero.cond("prone"):
        basics.append(("stand", "Get up", "", "self"))
    if any(hero.cond(c) for c in ("grabbed", "restrained", "immobilized")):
        basics.append(("escape", "Break free", "Athletics or Acrobatics against whoever holds you.", "self"))
    if hero.cond("sickened"):
        basics.append(("retch", "Fight the sickness", "A Fortitude save makes it better.", "self"))
    for id_, name, text, target in basics:
        add(f"basic:{id_}", name, "1", text, down, target=target, kind="basic")
    listed = set()
    for link in pack.own.get("skill_actions", []):
        id_ = link.partition(":")[2]
        node = pack.get(link)
        skill, against, _ = MANEUVERS.get(id_, ("", "", None))
        text = f"{skill.capitalize()} {sum(p['value'] for p in hero.stat(skill)):+d} against their {against.capitalize()}. {brief(node['text'])}" if skill else brief(node["text"])
        listed.add(link)
        add(f"do:{link}", node["name"], COST[1] if id_ != "treat-wounds" else "long", text, down or (table.blocked(link, node)) or ("takes too long for a fight" if id_ == "treat-wounds" and table.fighting else "") or ("needs training in Medicine" if id_ == "treat-wounds" and not hero.ranks["medicine"] else ""),
            target="ally" if id_ == "treat-wounds" else "enemy", kind="basic")

    for g in build.grants:
        act = g.node.get("act")
        if not act or g.id in listed or act.get("cost") == "reaction" or not act.get("cost") and not act.get("strike"):
            continue
        id_ = g.id.partition(":")[2]
        listed.add(g.id)
        cost = pack.own.get("costs", {}).get(id_) or cost_of(act.get("cost"))
        try:
            facts_ = numbers_of(table, g, act)
        except (ValueError, Cant):
            facts_ = ""
        by = "app" if works(table, g) else "story"
        add(f"do:{g.id}", g.name, COST.get(cost, "long"), (f"{facts_}. " if facts_ else "") + g.text, down or table.blocked(g.id, g.node) or ("takes too long for a fight" if cost == 9 and table.fighting else ""), target=aimed_at(pack, g, act), kind="ability", of=g.of, by=by,
            many=bool(act.get("area")), picks=picks(table, g))
    for key, item in hero.items.items():
        ref, node, _ = known(pack, item)
        if not node or node["kind"] not in ("consumable",) or node.get("weapon"):
            continue
        act = node.get("act") or {}
        heals = healing_of(item.name) or "healing" in node.get("traits", [])
        add(f"item:{key}", f"Use: {item.name}", "1", node["text"], down, target="ally" if heals else "enemy" if act.get("check") else "self", kind="item", count=item.count, by="app" if heals or act.get("check") else "story")

    ids: dict[str, None] = dict.fromkeys(build.focus)
    for c in build.castings:
        for r in range(11):
            ids |= dict.fromkeys(c.known.get(r, []))
    if table.font_left() or sheet.class_id == "cleric":
        ids[table.font_spell()] = None
    for id_ in sorted(ids, key=lambda k: ("cantrip" not in pack.spells[k]["traits"], pack.spells[k]["rank"], pack.spells[k]["name"])):
        spell = pack.spells[id_]
        cantrip = "cantrip" in spell["traits"]
        ways = table.ways_to_cast(id_)
        cost = cost_of(spell["time"])
        why = down or ("" if ways else "no focus point left" if id_ in build.focus else "no spell slot left") or ("takes too long for a fight" if cost == 9 and table.fighting else "")
        if spell["time"] == "reaction":
            why = why or "a reaction; tell the narrator when it applies"
        ranks = sorted({r for _, r, p in ways if p in ("slot", "font")})
        kind = spell_kind(pack, id_)
        rank = ways[0][1] if ways else spell["rank"]
        dice = "+".join(show(d["dice"], build.look) + (f" {d['type']}" if d.get("type") and not d.get("heals") else "") for d in heightened(spell, rank)) if spell.get("damage") else ""
        left = sum(table.slot_left(c, r, id_) for c, r, p in ways if p == "slot" and c.how == "prepared") + (table.font_left() if id_ == table.font_spell() else 0)
        add(f"spell:{id_}", spell["name"], COST.get(cost, "long") if spell["time"] != "reaction" else "reaction", spell_option(id_, spell)["text"], why, target={"enemy": "enemies" if spell.get("area") or "creatures" in spell.get("target", "") else "enemy", "ally": "ally", "party": "self", "self": "self"}.get(kind, ""), kind="spell",
            level=0 if cantrip else spell["rank"], slots=ranks, damage=dice, free="focus point" if id_ in build.focus and not cantrip else "", concentration=bool(spell.get("sustained")), of=next((c.name for c, _, _ in ways if c), build.cls["name"]), by="app" if kind else "story", count=left or None,
            many=bool(spell.get("area")) or "creatures" in spell.get("target", ""), focus=id_ in build.focus)

    has = lambda need, id_: not need or need in build.facts or id_ == "champions-reaction" and any(a in build.facts for a in table.CHAMPION)  # noqa: E731
    automatic = [{"id": id_, "name": name, "text": text, "reaction": reaction, "pool": "", "ready": id_ != "hero-points" or sheet.hero_points > 0, "off": id_ in sheet.auto_off} for id_, need, name, text, reaction in AUTOMATIC if has(need, id_)]
    pools = [{"id": "hero", "name": "Hero points", "left": sheet.hero_points, "max": 3, "back": "one after a long rest"}]
    if build.focus_points:
        pools.append({"id": "focus", "name": "Focus points", "left": max(0, build.focus_points - sheet.used.get("focus", 0)), "max": build.focus_points, "back": "short rest"})
    if sheet.class_id == "cleric":
        pools.append({"id": "font", "name": f"Divine font ({pack.spells[table.font_spell()]['name']})", "left": table.font_left(), "max": table.font_left() + sheet.used.get("font", 0), "back": "long rest"})
    if sheet.class_id == "alchemist":
        pools.append({"id": "vials", "name": "Versatile vials", "left": max(0, hero.vials - sheet.used.get("hour:vials", 0)), "max": hero.vials, "back": "short rest"})
    slots = []
    for c in build.castings:
        for r in range(1, 11):
            if c.slots[r]:
                left = sum(table.slot_left(c, r, s) for s in set(c.known.get(r, []))) if c.how == "prepared" else table.slot_left(c, r, "")
                slots.append({"level": r, "left": max(0, left), "max": c.slots[r], **({"of": c.name} if len(build.castings) > 1 else {})})
    attack, dc = hero.spell_numbers() if build.castings or build.focus else (None, None)
    return {
        "actions": items, "automatic": automatic, "pools": pools, "slots": slots, "pact": None,
        "features": [{"name": g.name, "text": g.text, "by": handled(g.node) if handled(g.node) != "story" or g.node.get("act") else "story", "note": "", "level": g.level, "kind": g.kind} for g in build.features],
        "skills": [{"name": s.capitalize() if s in SKILLS else s, "ability": SKILLS.get(s, "int"), "bonus": sum(p["value"] for p in hero.stat(s)), "trained": r > 0, "expert": r > 1, "rank": r} for s, r in build.ranks.items() if s in SKILLS or s.endswith("Lore")],
        "saves": [{"name": s.capitalize(), "bonus": sum(p["value"] for p in hero.stat(s)), "trained": True, "rank": build.ranks[s]} for s in SAVES] + [{"name": "Perception", "bonus": sum(p["value"] for p in hero.stat("perception")), "trained": True, "rank": build.ranks["perception"]}],
        "effects": [{"id": e["id"], "name": e["name"], "concentration": False, "left": left_of(e, table.now)} for e in hero.effects if not e.get("hidden")],
        "speed": hero.speed(), "initiative": sum(p["value"] for p in hero.stat("perception")) + sum(p["value"] for p in hero.flat({"initiative"}, set())), "spell_dc": dc, "spell_attack": attack, "class_dc": hero.class_dc(), "inspiration": False, "exhaustion": 0, "temp_hp": sheet.temp_hp,
        "hero_points": sheet.hero_points, "senses": [*build.senses, *hero.speeds()], "resist": sorted(f"{k} {n}" for k, n in hero.resists() if n), "immune": [], "languages": [x.replace("-", " ").capitalize() for x in ["common", *build.languages]], "tools": [],
        "fighting": table.fighting, "round": table.round,
        "foes": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp, "conditions": sorted(b.conditions), "facts": next((e["lore"] for e in b.effects if e.get("lore")), "")} for b in table.foes],
        "attuned": None, "put_away": [i.name for i in hero.items.values() if not i.equipped and (n := known(pack, i)[1]) and (n.get("weapon") or n.get("armor") or n.get("shield"))],
        "party": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.party],
    }


def works(table: Game, g) -> bool:
    """Does the app play this by itself?"""
    id_, act = g.id.partition(":")[2], g.node.get("act") or {}
    return id_ in MANEUVERS or hasattr(table, f"special_{id_.replace('-', '_')}") or id_ in table.pack.own.get("states", {}) or id_ in table.pack.own.get("stance_strikes", {}) or bool(act.get("strike") or act.get("heals") or act.get("damage") or (act.get("check") or {}).get("stat") in SAVES and (act.get("degrees") or act.get("conditions")))


def aimed_at(pack, g, act: dict) -> str:
    id_ = g.id.partition(":")[2]
    state = pack.own.get("states", {}).get(id_)
    if state:
        return "enemy" if state.get("who") == "them" else "self"
    if act.get("heals") or id_ in ("battle-medicine", "treat-wounds"):
        return "ally"
    if act.get("strike") or act.get("damage") or act.get("degrees") or (act.get("check") or {}).get("stat") in SAVES or id_ in MANEUVERS or id_ in ("devise-a-stratagem", "exploit-vulnerability", "taunt"):
        return "enemies" if act.get("area") else "enemy"
    return "self"


def numbers_of(table: Game, g, act: dict) -> str:
    out = []
    build = table.hero.build
    for formula, kind, *_ in act.get("damage", []):
        out.append(f"{shown(formula, build)} {kind}")
    if (stat := (act.get("check") or {}).get("stat")) in SAVES:
        dc = act["check"].get("dc")
        out.append(f"{stat.capitalize()} save against {dc if isinstance(dc, int) else table.hero.class_dc()}")
    return ", ".join(out)


def picks(table: Game, g) -> dict:
    """What has to be decided when using it."""
    hero, out = table.hero, {}
    act = g.node.get("act") or {}
    if act.get("strike"):
        want = act["strike"].get("with", "")
        ways = [w for w in hero.weapons().values() if (want != "melee" or not w.ranged) and (want != "ranged" or w.ranged) and (want != "unarmed" or w.category == "unarmed")]
        if len(ways) > 1:
            out["weapon"] = [{"id": w.key, "name": w.name} for w in ways]
    if g.id == "action:spellstrike":
        spells = [s for c in hero.build.castings for r, known_ in c.known.items() for s in known_ if ("attack" in table.pack.spells[s]["traits"] or table.pack.spells[s].get("save")) and (r == 0 or table.slot_left(c, r, s) > 0)]
        out["spell"] = [{"id": s, "name": table.pack.spells[s]["name"]} for s in dict.fromkeys(spells)]
    return out


def left_of(e: dict, now: int) -> str:
    if e.get("rounds") is not None:
        return f"{e['rounds']} rounds" if e["rounds"] != 1 else "1 round"
    if e.get("until") is None:
        return ""
    m = max(0, e["until"] - now)
    return f"{m} minutes" if m < 120 else f"{m // 60} hours" if m < 2880 else f"{m // 1440} days" if m < 1440 * 60 else ""


