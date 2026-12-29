"""Between the saved world and the table: seats everyone, plays a round, and writes the result back."""
import random
import re

from ..rules import NpcStats
from . import items as things
from .bodies import CONDITIONS as CONDITIONS, Creature, Hero
from .build import SHORT, SKILLS, XP, Build
from .dice import Tape, value
from .menu import menu as menu
from .pack import load
from .table import Table

MODE, NAME = "dnd5e", "D&D 5e"
DARK = re.compile(r"\b(dark\w*|dim|night|black|gloom\w*|dusk|moonl\w+|starl\w+|candle\w*|torch\w*)\b", re.I)
DIFFICULTY = {"easy": 10, "medium": 13, "hard": 16, "very hard": 20}
HARM = {"minor": "1d4", "serious": "2d6", "deadly": "3d8"}
WORTH = {"none": 0, "helps": 2, "hinders": -2, "hinders a lot": -4}


def difficulty(name: str, level: int) -> int:
    return DIFFICULTY[name]


def narrated(pack) -> list[dict]:
    """What the app doesn't work out by itself, or only in part. The narrator has to respect the text."""
    groups = (("Class abilities", pack.features), ("Species", pack.species), ("Feats", pack.feats), ("Invocations", pack.invocations), ("Metamagic", pack.metamagic), ("Spells", pack.spells), ("Magic items", pack.items))
    out = []
    for name, group in groups:
        found: dict[str, set[str]] = {"story": set(), "part": set()}

        def look(x) -> None:
            if isinstance(x, dict):
                if x.get("by") in found and x.get("name") and not x.get("group"):
                    found[x["by"]].add(x["name"])
                x = list(x.values())
            for y in x if isinstance(x, list) else []:
                look(y)

        look(group)
        out.append({"name": name, "whole": sorted(found["story"]), "part": sorted(found["part"])})
    return out


def known(sheet) -> bool:
    return sheet.class_id in load().classes


def hero_of(world, name: str) -> Hero:
    return Hero("player", name, world.sheet.dnd5e, world.inventory, load())


def refresh(sheet, items: dict) -> None:
    """Writes the worked-out numbers onto the sheet, where the rest of the app reads them."""
    pack = load()
    if sheet.class_id not in pack.classes:
        return
    hero = Hero("player", "", sheet, items, pack)
    build = hero.build
    before = sheet.max_hp
    sheet.class_name = build.cls["name"] + (f" ({pack.subclasses[build.subclass]['name']})" if build.subclass else "")
    sheet.abilities = {SHORT[a]: max(1, min(30, v)) for a, v in build.scores.items()}
    sheet.max_hp = min(999, hero.max_hp)
    sheet.armor_class = max(5, min(30, hero.ac()))
    sheet.skills = [s for s in SKILLS if s in build.skills]
    sheet.saves = [SHORT[a] for a in SHORT if a in build.saves]
    if sheet.max_hp > before and sheet.hp == before:
        sheet.hp = sheet.max_hp
    sheet.hp = min(sheet.hp, sheet.max_hp)
    sheet.hit_dice = min(sheet.hit_dice, sheet.level)


def start_fresh(sheet, items: dict) -> None:
    """A new character: full hit points and everything unspent."""
    refresh(sheet, items)
    sheet.hp, sheet.hit_dice, sheet.temp_hp = sheet.max_hp, sheet.level, 0
    sheet.used, sheet.slots_used, sheet.effects = {}, [0] * 9, []
    sheet.death_successes = sheet.death_failures = 0
    sheet.auto_off = ["hellish-rebuke"]  # it would burn a warlock's few slots without being asked
    if sheet.xp < XP[sheet.level - 1]:
        sheet.xp = XP[sheet.level - 1]
    if any(o["op"] == "inspire" for g in Build(sheet, items).grants for t in g.node.get("on", []) if t["on"] == "long_rest" for o in t["do"]):
        sheet.inspiration = True


def seat(world, name: str, tape: Tape, relaxed=False, foes=()) -> Table:
    """A table with everyone who takes part. `foes`: new enemies as {id, name, threat, count}."""
    pack = load()
    hero = hero_of(world, name)
    active = {g.path[5:] for g in hero.build.grants if g.kind == "item"}
    hero.effects[:] = [e for e in hero.effects if not e.get("item") or e["item"] in active]
    bodies = [hero]
    for key, person in world.characters.items():
        if person.here and person.alive and person.companion:
            bodies.append(Creature(key, person.name, give(world, person), pack, person.threat, person, "party"))
    fight = world.fight
    for f in fight.get("foes", []):
        if person := world.characters.get(f.get("person", "")):
            bodies.append(Creature(f["id"], person.name, give(world, person), pack, person.threat, person))
        elif not f.get("person"):
            bodies.append(Creature(f["id"], f["name"], NpcStats(**f["stats"]), pack, f.get("threat", "")))
    known = {b.id for b in bodies}
    for f in foes:
        if f["id"] not in known:
            person = world.characters.get(f["id"])
            stats = give(world, person) if person else NpcStats(**f["stats"])
            bodies.append(Creature(f["id"], f["name"], stats, pack, f.get("threat", ""), person))
    place = world.place
    night = not 6 * 60 <= world.minutes < 20 * 60
    dark = bool(DARK.search(place.light)) if place and place.light else night
    table = Table(pack, hero, bodies, tape, fighting=bool(foes) or bool(fight), round_=fight.get("round", 0), first=fight.get("first", "party"), now=world.now, dark=dark, relaxed=relaxed)
    table.purse = world.money
    for e in list(hero.effects):
        if e.get("summons"):
            table.join_summons(hero, e)
    return table


def scene(world, name: str, foes=()) -> tuple[list[dict], list[dict], list[dict]]:
    """(party members who can act with their options, everyone on the player's side, enemies), for choosing what members do."""
    table = seat(world.model_copy(deep=True), name, Tape(random.Random(0)), foes=foes)
    line = lambda b: {"id": b.id, "name": b.name, "share": b.hp / max(1, b.max_hp)}  # noqa: E731
    mates = [b for b in table.bodies if b.side == "party"]
    return [{**line(b), "options": o} for b in mates if b.person and b.person.companion and b.hp > 0 and (o := table.member_options(b))], [line(b) for b in mates], [line(b) for b in table.foes]


def give(world, person) -> NpcStats:
    """Numbers for someone: those of the creature in the rules they are, else the usual for their threat."""
    if person.stats.dnd5e is None and world._atlas:
        world._atlas.numbers(world, person)
    if person.stats.dnd5e is None:
        person.stats.dnd5e = stats_for(person.name, person.role, person.threat)
        person.threat = person.threat or "ordinary"
    return person.stats.dnd5e


def weapon_names() -> dict[str, str]:
    pack = load()
    return {n: k for n, k in pack.by_name.items() if pack.equipment[k].get("weapon")}


def armed(world, person) -> bool:
    """Do their own numbers say what they fight with?"""
    stats = give(world, person)
    return bool(stats.damage or stats.monster)


def stats_for(name: str, role: str, threat: str) -> NpcStats:
    pack = load()
    if key := pack.find_monster(name, role):
        m = pack.monsters[key]
        return NpcStats(level=max(1, min(30, round(m["cr"]))), hp=m["hp"], max_hp=m["hp"], defence=m["ac"], attack=max([0, *(a["bonus"] for a in m.get("acts", []) if "bonus" in a)]), monster=key, kind=m["type"])
    return NpcStats.for_threat("dnd5e", threat)


def expire(world) -> list[str]:
    """Effects whose time is up. Counted by the clock of the story."""
    gone = []
    for effects in [world.sheet.dnd5e.effects, *(p.stats.dnd5e.effects for p in world.characters.values() if p.stats.dnd5e)]:
        for e in list(effects):
            if e.get("until") is not None and world.now >= e["until"]:
                effects.remove(e)
                gone.append(e["name"])
    return gone


def play(world, name: str, roll: dict, relaxed=False, rng: random.Random | None = None) -> list[dict]:
    """Plays the round in `roll["plan"]` with the dice in `roll["tape"]`, and fills in the result. Same tape, same result."""
    plan = roll["plan"]
    tape = Tape(rng or random.SystemRandom(), roll.get("tape"))
    ended = expire(world)
    world_items = {k: i.name for k, i in world.inventory.items()}
    table = seat(world, name, tape, relaxed, plan.get("foes", []))
    hero, sheet = table.hero, table.hero.sheet
    level_before = sheet.level
    for text in ended:
        table.say(f"{text} has run out", hero)
    for key in plan.get("finish", []):
        if (person := world.characters.get(key)) and person.alive:
            person.alive = False
            table.say(f"{name} strikes {person.name}, who already lies helpless on the ground; it is a killing blow", hero, down=key)
    fought = table.fighting
    if plan.get("ends") == "always":
        table.finish_fight()
    table.picks = plan.get("party", {})
    table.run(plan["uses"])
    if plan.get("ends") == "success" and table.fighting and table.main and table.main["ok"]:
        table.finish_fight()
    fled = bool(plan.get("ends")) and not table.fighting
    if fought and not table.fighting and hero.hp > 0:
        for b in table.bodies:
            if b.person and b.person.companion and b.hp == 0:
                table.heal(b, 1)
                table.say(f"{b.name} comes round, badly hurt", b)
    roll["tape"] = tape.rolled
    store(world, table)
    refresh(sheet, world.inventory)
    main = table.main or {"skill": "Turn", "dice": [], "die": 0, "edge": "none", "bonuses": [], "total": 0, "target": 0, "outcome": "failure" if table.failed else "success"}
    roll |= {k: v for k, v in main.items() if k not in ("ok", "crit", "net")}
    roll |= {"kind": "turn", "events": table.events, "damage": table.taken, "damage_taken": table.taken, "in_fight": table.fighting, "hp": sheet.hp, "max_hp": sheet.max_hp, "level": level_before}
    roll.pop("initiative", None)
    if table.initiative:
        roll["initiative"] = table.initiative
    if table.xp:
        roll["xp"] = table.xp
    roll["bystanders"] = [p.name for k, p in world.characters.items() if p.here and p.alive and not p.companion and k not in {b.id for b in table.bodies}
                          and not (p.stats.dnd5e and p.stats.dnd5e.hp == 0)]
    roll["standing"] = [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.foes] if table.fighting else []
    roll["ended"] = fled
    roll["spent"] = [i for i in (world_items.get(k) for k in table.spent_items) if i]
    roll["struck"] = [b.id for b in table.bodies if not b.is_hero and (b.hp > 0 or b.side == "party")]
    if table.items:
        roll["made"] = [i["name"] for i in table.items]
    changes = [{"text": e["text"], "event": True, "character": e["target"] if e.get("target") in world.characters else "player"} for e in table.events if e.get("damage") or e.get("heal") or e.get("down")]
    if table.xp:
        changes.append({"text": f"{table.xp} experience points", "character": "player"})
    return changes


def store(world, table: Table) -> None:
    sheet = table.hero.sheet
    for e in sheet.effects:
        for x in e.get("summons", []):
            if isinstance(x["stats"], NpcStats):
                x["stats"] = x["stats"].model_dump()
        if e.get("summons"):
            e["summons"] = [x for x in e["summons"] if x["stats"]["hp"] > 0]
        if e.get("grows"):
            e["age"] = e.get("age", 0) + 1
    sheet.effects[:] = [e for e in sheet.effects if e.get("summons") != []]
    world.fight = {}
    if table.fighting:
        foes = []
        for b in table.bodies:
            if b.side == "foes" and b.hp > 0:
                foes.append({"id": b.id, "name": b.name, "threat": b.threat, **({"person": b.id} if b.person else {"stats": b.stats.model_dump()})})
        world.fight = {"round": table.round, "first": table.first, "foes": foes}
    world.fight_round = table.round if table.fighting else 0
    sheet.xp += table.xp
    world.money = max(0, world.money - table.purse_spent)
    from ..world import Item, new_id
    for key in table.spent_items:
        if item := world.inventory.get(key):
            item.count -= 1
            if item.count < 1:
                del world.inventory[key]
    for key in table.faded:
        if item := world.inventory.get(key):
            item.magic, item.ref = "none", item.ref or things.of(table.pack, item)[1].get("ref", "")
    for made in table.items:
        old = next((i for i in world.inventory.values() if i.name == made["name"]), None)
        if old:
            old.count += made["count"]
        else:
            world.inventory[new_id()] = Item(**made)


def best_attack(sheet, items: dict) -> tuple[int, str, int, str] | None:
    """(to hit, damage, how many, type) of what they hit hardest with, for a companion's card."""
    hero = Hero("player", "", sheet, items, load())
    shown = menu(Table(load(), hero, [hero], Tape(random.Random(0))))["actions"]
    ways = [a for a in shown if a["kind"] == "attack" and a.get("damage") and "hit" in a]
    if not ways:
        return None
    best = max(ways, key=lambda a: a["hit"] + a.get("times", 1) * average(a["damage"]))
    kind = re.search(r"to hit, \S+ (\w+)", best.get("text", ""))
    return max(0, best["hit"]), best["damage"], best.get("times", 1), kind[1] if kind else "bludgeoning"


def average(dice: str) -> float:
    return sum((int(n or 1) * (int(d) + 1) / 2) if d else int(flat) for n, d, flat in re.findall(r"(\d*)d(\d+)|([+-]?\d+)", dice))


def dead(sheet) -> bool:
    return sheet.death_failures >= 3


def spare(sheet) -> None:
    """The story lets them live after all."""
    sheet.death_failures = sheet.death_successes = 0


def quest_xp(level: int) -> int:
    """A finished quest is worth a quarter of the way to the next level."""
    return (XP[level] - XP[level - 1]) // 4 if level < 20 else 0


def hit_die(sheet) -> int:
    return load().classes[sheet.class_id]["hit_die"]


def rest(world, name: str, kind: str, dice: int | None = None) -> str:
    """A short or long rest outside the turn order. `dice`: hit dice to spend; None: as many as make sense."""
    table = seat(world, name, Tape(random.SystemRandom()))
    hero = table.hero
    if dice is None:
        each = max(1, hero.build.cls["hit_die"] // 2 + 1 + hero.mod("con"))
        dice = -(-(hero.max_hp - hero.hp) // each)
    got = table.short_rest(hero, dice) if kind == "short" else table.long_rest(hero)
    store(world, table)
    refresh(hero.sheet, world.inventory)
    more = [e["text"] for e in table.events if "regains" in e["text"] and "hit points" not in e["text"]]
    return ". ".join([f"Regained {got} hit points", *more])


def night(world) -> int:
    """Minutes a long rest takes."""
    return 240 if any(m["k"] == "trance" for m in Build(world.sheet.dnd5e, world.inventory).mods) else 480


def after_story(world) -> list[str]:
    """The story may have changed what they wear or carry, and time went by. Returns what has run out."""
    if world.fight and not world.fight["foes"]:  # the last enemy changed sides
        table = seat(world, "", Tape(random.Random(0)))
        table.finish_fight()
        store(world, table)
    ended = expire(world)
    time_goes_by(world)
    refresh(world.sheet.dnd5e, world.inventory)
    return ended


def time_goes_by(world) -> None:
    """Things regain charges at dawn, and some heal whoever wears them."""
    sheet, pack = world.sheet.dnd5e, load()
    roll = random.SystemRandom().randint
    throw = lambda formula, env=None: value(formula, env or {}, lambda n, sides: sum(roll(1, sides) for _ in range(n)))  # noqa: E731
    since = world.now - sheet.used.get("clock", world.now)
    sheet.used["clock"] = world.now
    if since > 0 and sheet.hp > 0 and not world.fight and any(i.equipped for i in world.inventory.values()):
        hero = hero_of(world, "")
        for m in hero.mods("regen"):
            hero.hp = min(hero.max_hp, hero.hp + sum(throw(m["value"]) for _ in range(min(200, since // m["minutes"]))))
    things.new_day(pack, world.inventory, sheet.used, world.now, throw)
