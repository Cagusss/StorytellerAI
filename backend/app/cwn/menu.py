"""Everything a character of Cities Without Number can do right now, for the actions window and for the model that reads typed text."""
from ..five.dice import show
from .build import SHORT
from .people import INJURIES, Weapon
from .table import HACKS, LAST_ROUND, Table, shown_effects

PLAYED = {"educated", "focused", "ghost", "hacker", "hard-to-kill", "killing-blow", "masterful-expertise", "on-target", "operators-fortune", "prodigy", "veterans-luck", "voice-of-the-people", "alert", "all-natural", "armsmaster",
          "close-combatant", "deadeye", "healer", "shocking-assault", "snipers-eye", "specialist", "unarmed-combatant", "whirlwind-assault", "expert-programmer", "assassin", "ace-driver", "roamer", "diplomat"}
PLAYED_CYBER = {"active-sense-processor", "aesthetic-augmentation-suite", "body-blades-i", "body-blades-ii", "coordination-augment-i", "coordination-augment-ii", "cranial-jack", "cybernetic-infrastructure-baseline", "dermal-armor-i", "dermal-armor-ii",
                "dermal-armor-iii", "dermal-armor-trauma-shielding", "emergency-stabilization-factor", "enhanced-reflexes-i", "enhanced-reflexes-ii", "enhanced-reflexes-iii", "eye-mod-dazzler", "eye-mod-flechette-launcher", "eye-mod-tactical-view",
                "funes-complex", "gunlink", "iron-hand-aegis", "limbgun", "medical-support-readout", "muscle-fiber-replacement-i", "muscle-fiber-replacement-ii", "prosthetic-cyber-i", "prosthetic-cyber-ii", "reaction-booster-i", "reaction-booster-ii",
                "recovery-support-unit", "redundant-systems", "retribution-shield", "shock-fists", "skull-citadel", "trajectory-optimization-node", "cyberlimb", "synthlimb", "cybereyes", "syntheyes"}
APP_DRUGS = ("lurch", "panacea", "avalanche", "olympus", "boneshaker")
OTHER_WORDS = {"stealth": "sneak", "athletics": "exert", "acrobatics": "exert", "deception": "talk", "persuasion": "talk", "intimidation": "lead", "perception": "notice", "insight": "notice", "investigation": "notice", "hacking": "program", "computers": "program",
               "lockpicking": "fix", "sleight of hand": "sneak", "security": "fix", "mechanics": "fix", "repair": "fix", "medicine": "heal", "first aid": "heal", "driving": "drive", "piloting": "drive", "survival": "survive", "knowledge": "know", "streetwise": "connect",
               "shooting": "shoot", "firearms": "shoot", "fighting": "stab", "melee": "stab", "brawling": "punch", "performance": "perform", "leadership": "lead", "bureaucracy": "administer", "climb": "exert"}


def signed(n: int) -> str:
    return f"+{n}" if n >= 0 else str(n)


def hurts(hero, w: Weapon) -> str:
    """ "1d8+2, or 3 on a miss" """
    adds = hero.adds(w)
    return show(f"{w.damage}+{adds}" if adds >= 0 else f"{w.damage}{adds}", {}) + (f"{adds:+d}" if adds < 0 else "")


def menu(table: Table) -> dict:
    hero, pack, sheet = table.hero, table.pack, table.hero.sheet
    items: list[dict] = []
    down = "" if hero.up else "unconscious"
    fighting = table.fighting

    def add(id_, name, text="", why="", **more):
        items.append({k: v for k, v in {"id": id_, "name": name, "cost": "action", "text": text, "why": why, **more}.items() if v not in (None, "", [], {})} | {"ready": not why})

    for key, w in hero.weapons().items():
        text = [f"{signed(hero.to_hit(w))} to hit, {hurts(hero, w)} damage" if w.damage != "0" else f"{signed(hero.to_hit(w))} to hit"]
        if w.shock:
            text.append(f"Shock {max(1, w.shock + hero.adds(w, shock=True))} even on a miss" + ("" if hero.shocking else f" against a melee AC of {w.shock_ac} or less"))
        if w.lethal:
            text.append(f"Trauma Die {w.trauma_die}, x{w.trauma}")
        if w.grenade:
            text.append(f"Reaches {'several' if w.damage != '0' else 'everyone near'}; thrown against 10")
        riders = [{"id": "execute", "name": "From ambush", "text": "Only on someone who suspects nothing, as the first blow. They go down at once unless they make a Physical save.", "cost": "they must not see it coming", "group": "way", "ready": not fighting, "why": "the fight has begun"}] if not w.grenade else []
        if "burst" in w.tags:
            riders.append({"id": "burst", "name": "Burst", "text": "Three shots at once.", "cost": "+2 to hit and damage", "group": "way", "ready": True})
        if not w.ranged:
            riders.append({"id": "charge", "name": "Charge", "text": "Easier to hit, and easier to be hit until the round is over.", "cost": "+2 to hit, 2 less AC", "group": "way", "ready": True})
        if w.lethal and not w.grenade:
            riders.append({"id": "spare", "name": "Spare them", "text": "Only knocks out. No Trauma Die.", "cost": "not deadly", "group": "aim", "ready": True})
        add(f"attack:{key}", w.name, ". ".join(text), down or hero.hindered_by(w), kind="attack", target="enemy", hit=hero.to_hit(w), damage=hurts(hero, w) if w.damage != "0" else "", riders=riders, count=hero.items[w.item].count if w.grenade and w.item in hero.items else None)
    add("basic:defend", "Take cover and defend", "2 more AC, shots at you are harder still, and no Shock, but no attack.", down, kind="basic", target="self")
    add("basic:move", "Move", "Change your place or get away.", down, kind="basic", target="self", cost="move")
    strain = "" if hero.room >= 1 else "your body can't take more strain"
    broken = "implants need repair" if "failing implants" in hero.hurts else ""
    for id_, implant, name, text in (("dazzle", "eye-mod-dazzler", "Dazzler", "Enemies who fail a Physical save have 4 less AC and to hit for some rounds."), ("shrapnel", "retribution-shield", "Retribution Shield", "2d6 damage to every enemy close by; an Evasion save halves it."),
                                     ("shock-fists", "shock-fists", "Shock Fists", "Unarmed attacks do 1d8 more for the rest of the fight.")):
        if implant in hero.implants:
            add(f"ability:{id_}", name, f"{text} Costs 1 System Strain.", down or broken or strain or ("" if not hero.used.get(f"scene:{id_}") else "used in this scene"), kind="ability", cost="bonus", target="self", by="app")
    if "whirlwind-assault" in hero.foci:
        add("ability:whirlwind", "Whirlwind Assault", "Your Shock hits every enemy close by. Once in each scene.", down or ("used in this scene" if hero.used.get("scene:whirlwind") else "" if fighting else "only in a fight"), kind="ability", cost="bonus", target="self", by="app")
    for key, item in hero.items.items():
        r, name = hero.rules[key], item.name.casefold()
        if "medkit" in name or "med kit" in name:
            add(f"item:{key}", f"Use: {item.name}", f"First aid: 1d6{signed(hero.skills.get('heal', -1))} hit points for 1 System Strain, as often as the body can take it.", down or ("takes a minute, not in a fight" if fighting else ""), kind="item", target="ally", by="app")
        elif r.get("kind") == "Drug" and "trauma patch" not in name:
            cost = r.get("strain") or 0
            add(f"item:{key}", f"Use: {item.name}", r.get("text", ""), down or (strain if cost and hero.room < cost else ""), kind="item", target="ally", count=item.count, by="app" if any(d in name for d in APP_DRUGS) else "story", cost="action" if "lurch" in name else "bonus")
    left, most = table.access()
    programs = table.programs()
    deck = next((hero.items[k].name for k, r in hero.rules.items() if r.get("kind") == "Deck"), "")
    for id_ in programs:
        v = pack.items[id_]
        if v["kind"] != "Verb" or not deck:
            continue
        fits = [s for s in programs if pack.items[s]["kind"] == "Subject" and pack.items[s]["subject"] in v["targets"]]
        cost = v.get("access_cost") or 0
        chance = hero.total("program") + (v.get("mod") or 0) - ("cranial-jack" not in hero.implants)
        why = down or ("needs a fitting Subject" if not fits else "" if left >= cost else "no Access left")
        add(f"ability:hack:{id_}", f"Hack: {v['name']}", f"2d6{signed(chance)} against 8, or 2 less without a cable against someone's implants or drones. {'Costs 1 Access. ' if cost else ''}{v['text']}", why, kind="ability", target="enemy" if fighting and id_ in HACKS else "", of="Programs",
            cost="bonus" if "hacker" in hero.edges else "action", by="app" if id_ in HACKS else "story", picks={"option": [{"id": s, "name": pack.items[s]["name"]} for s in fits]} if fits and not fighting else {})
    lucky = "veterans-luck" in hero.edges
    ready = lambda key: not hero.used.get(key)  # noqa: E731
    automatic = [
        (lucky, "luck-defend", "Veteran's Luck: an attack that hits you misses", "Once in a scene, shared with the next one.", "scene:luck"), (lucky, "luck-attack", "Veteran's Luck: your miss is a hit", "Once in a scene, shared with the one above.", "scene:luck"),
        ("iron-hand-aegis" in hero.implants, "iron-hand", "Iron Hand Aegis: catch a bullet", "Once in a scene.", "scene:iron-hand"), ("trajectory-optimization-node" in hero.implants, "node", "Trajectory Optimization Node: your miss is a hit", "Once in a scene. Shots need a Gunlink.", "scene:node"),
        ("gunlink" in hero.implants, "gunlink", "Gunlink: roll a missed shot again", "Once in a scene.", "scene:gunlink"), ("masterful-expertise" in hero.edges, "masterful", "Masterful Expertise: roll a failed check again", "Once in a scene, not for combat skills.", "scene:masterful"),
        ("ghost" in hero.edges, "ghost", "Ghost: roll a failed Sneak check again", "Once in a scene.", "scene:ghost"), ("ace-driver" in hero.foci, "driver", "Ace Driver: roll a failed check with vehicles again", "Once in a scene.", "scene:driver"),
        (hero.foci.get("roamer") == 2, "roamer", "Roamer: roll a failed check on the road again", "Once in a scene.", "scene:roamer"), ("funes-complex" in hero.implants, "funes", "Funes Complex: roll a failed check of the mind again", "Once a day.", "day:funes"),
        ("operators-fortune" in hero.edges, "fortune", "Operator's Fortune: a failed check or a blow that takes you down doesn't happen", "Once a day, and it fails one time in six.", "day:fortune"), ("redundant-systems" in hero.implants, "redundant", "Redundant Systems: burn out in place of a lasting injury", "They are gone after that.", ""),
    ]
    reflexes = [i for i in hero.implants if i.startswith("enhanced-reflexes")]
    pools = [{"id": "strain", "name": "System Strain left", "left": int(max(0, hero.room)), "max": int(max(0, hero.most_strain - hero.permanent_strain)), "back": "1 each night"}]
    if hero.soak_most:
        pools.append({"id": "soak", "name": "Armor takes", "left": hero.soak, "max": hero.soak_most, "back": "each fight"})
    if deck:
        pools.append({"id": "access", "name": "Access", "left": left, "max": most, "back": "an hour, once a day"})
    if reflexes:
        pools.append({"id": "reflexes", "name": "Enhanced Reflexes: one more action", "left": max(0, (n := 2 if "enhanced-reflexes-iii" in reflexes else 1) - hero.used.get("scene:reflexes", 0)), "max": n, "back": "each scene"})
    foe = lambda b: ", ".join(x for x in (f"AC {b.armor(True)} against shots, {b.armor(False)} in melee", f"armor takes {b.soak} more" if b.soak else "", "has implants" if b.wired and not b.machine else "a machine" if b.machine else "") if x)  # noqa: E731
    return {
        "actions": items, "automatic": [{"id": i, "name": n, "text": t, "ready": not key or ready(key), "off": i in sheet.auto_off} for has, i, n, t, key in automatic if has], "pools": pools, "slots": [], "pact": False, "features": features(hero),
        "skills": [{"name": s["name"], "bonus": hero.total(k), "trained": k in hero.skills, "expert": hero.skills.get(k, 0) >= 3, "attribute": SHORT[hero.check_parts(k)[2]], "level": hero.skills.get(k, -1)} for k, s in pack.skills.items()],
        "saves": [{"name": k.capitalize(), "bonus": 20 - hero.save(k), "needs": hero.save(k), "trained": True} for k in ("physical", "evasion", "mental", "luck")],
        "effects": [*shown_effects(hero), *([{"id": "frail", "name": "Frail", "concentration": False, "left": "until treated"}] if sheet.frail else []), *([{"id": "dying", "name": "Mortally injured", "concentration": False, "left": f"{max(0, LAST_ROUND + 1 - sheet.dying)} rounds to live"}] if sheet.dying and not hero.up else [])],
        "speed": 10, "initiative": hero.mod("dex") + 2 * ("reaction-booster-i" in hero.implants), "spell_dc": None, "spell_attack": None, "inspiration": False, "exhaustion": 0, "temp_hp": sheet.temp_hp,
        "senses": [], "trauma_target": hero.trauma_target, "resist": [], "immune": ["Shock"] if hero.shock_free else [], "languages": [], "tools": [],
        "fighting": fighting, "round": table.round, "foes": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp, "conditions": [e["name"] for e in b.effects], "facts": foe(b)} for b in table.foes], "attuned": None,
        "put_away": [i.name for k, i in hero.items.items() if not i.equipped and hero.rules[k].get("kind") in ("Weapon", "Armor", "Cyberware") and "grenade" not in (hero.rules[k].get("tags") or [])],
        "party": [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.party], "alike": {w: pack.skills[s]["name"] for w, s in OTHER_WORDS.items()}, "check_riders": [],
    }


def features(hero) -> list[dict]:
    """Edges, Foci, implants and lasting injuries."""
    out = []
    for f in hero.build.features if hero.build else []:
        gift = hero.build.gifts.get(f["id"], "")
        out.append({"name": f["name"] + (f" ({hero.build.label(gift)})" if gift and f["id"] in ("specialist", "prodigy") else ""), "text": f["text"], "by": "app" if f["id"] in PLAYED else "story", "note": "", "level": f["level"]})
    for id_, key in hero.implants.items():
        out.append({"name": hero.items[key].name, "text": hero.rules[key].get("text", ""), "by": "app" if id_ in PLAYED_CYBER else "story", "note": "implant", "level": 1})
    for name, text in INJURIES.values():
        if name.casefold() in hero.hurts:
            out.append({"name": name, "text": text + ".", "by": "app", "note": "lasting injury", "level": 1})
    return out


