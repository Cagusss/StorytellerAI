"""Cities Without Number between the saved world and the table: seats everyone, plays a round, and writes the result back.
The same functions as five/play.py, so the rest of the app doesn't need to know which rules are played."""
import random
import re

from ..five.dice import Tape
from ..rules import NpcStats
from .build import SHORT, XP as XP
from .menu import menu as menu
from .pack import load
from .people import CONDITIONS as CONDITIONS, MENDED_BY, Hero, Npc, block_for
from .table import LAST_ROUND, Table

MODE, NAME = "cwn", "Cities Without Number"
DIFFICULTY = {"easy": 6, "medium": 8, "hard": 10, "very hard": 12}
HARM = {"minor": "1d4", "serious": "1d8", "deadly": "2d6"}
WORTH = {"none": 0, "helps": 1, "hinders": -1, "hinders a lot": -2}
QUEST = 3  # experience for a finished quest, what the book gives for a mission
SCENE = 15  # minutes
AID = 3  # how often a medkit is used in one rest


def difficulty(name: str, level: int) -> int:
    return DIFFICULTY[name]


def narrated(pack) -> list[dict]:
    """What the app doesn't work out by itself. The narrator has to respect the text."""
    from .menu import PLAYED, PLAYED_CYBER
    gear = lambda kind, but: sorted(i["name"] for k, i in pack.items.items() if i["kind"] == kind and k not in but)  # noqa: E731
    return [{"name": "Edges and Foci", "whole": sorted(o["name"] for g in (pack.edges, pack.foci) for k, o in g.items() if k not in PLAYED), "part": []},
            {"name": "Cyberware", "whole": gear("Cyberware", PLAYED_CYBER), "part": []},
            {"name": "Left to the story", "whole": ["Distances and positions, vehicles and chases, drones of your own, suppressive fire, the layout of networks, how much a deck can hold, Heat, contacts, upkeep, modifications of gear"], "part": []},
            {"name": "Not included", "whole": ["The rules for magic", "Rolling the skills of a background three times instead of choosing two"], "part": []}]


def known(sheet) -> bool:
    """Every sheet of these rules has the numbers it takes, also one that nobody has worked on yet."""
    return True


def hero_of(world, name: str) -> Hero:
    return Hero(name, world.sheet.cwn, world.inventory, load(), world._atlas)


def refresh(sheet, items: dict) -> None:
    """Writes the worked-out numbers onto the sheet, where the rest of the app reads them."""
    hero = Hero("", sheet, items)
    have = " ".join(hero.implants)
    mended = [w for part, words in MENDED_BY.items() if part in have or part == "limb" and "neolimb" not in have and re.search(r"cyberlimb|synthlimb", have) for w in words]
    if mended:
        sheet.conditions = [c for c in sheet.conditions if not any(c.casefold().startswith(w) for w in mended)]
        hero = Hero("", sheet, items)
    if hero.build:
        most = own if isinstance(own := sheet.overrides.get("max_hp"), int) else hero.build.max_hp(hero.mod("con"))
        if most != sheet.max_hp:
            lost = sheet.max_hp - sheet.hp
            sheet.max_hp, sheet.hp = most, max(1, most - lost) if sheet.hp else 0
        sheet.skills = dict(hero.skills)
        sheet.class_name = hero.build.type["name"] if sheet.class_id != "custom" else (hero.pack.backgrounds.get(sheet.background) or {"name": "Operator"})["name"]
        sheet.abilities = {n: hero.scores[a] for a, n in SHORT.items()}
    sheet.armor_class, sheet.melee_ac = max(1, min(40, hero.ranged_ac)), max(1, min(40, hero.melee_ac))


def start_fresh(sheet, items: dict) -> None:
    sheet.effects, sheet.used, sheet.temp_hp, sheet.dying, sheet.strain, sheet.frail = [], {}, 0, 0, 0, False
    refresh(sheet, items)
    sheet.hp = sheet.max_hp


def seat(world, name: str, tape: Tape, relaxed=False, foes=()) -> Table:
    """A table with everyone who takes part. `foes`: new enemies as {id, name, threat, stats}."""
    pack, atlas, hero = load(), world._atlas, hero_of(world, name)
    bodies = [hero]
    npc = lambda id_, called, stats, threat, person=None, side="foes": bodies.append(Npc(id_, called, stats, pack, threat, person, side, atlas))  # noqa: E731
    for key, person in world.characters.items():
        if person.here and person.alive and person.companion:
            npc(key, person.name, give(world, person), person.threat, person, "party")
    fight = world.fight
    for f in fight.get("foes", []):
        if person := world.characters.get(f.get("person", "")):
            npc(f["id"], person.name, give(world, person), person.threat, person)
        elif not f.get("person"):
            npc(f["id"], f["name"], NpcStats(**f["stats"]), f.get("threat", ""))
    here, new = {b.id for b in bodies}, 0
    for f in foes:
        if f["id"] not in here:
            person = world.characters.get(f["id"])
            npc(f["id"], f["name"], give(world, person) if person else NpcStats(**f["stats"]), f.get("threat", ""), person)
            new += 1
    return Table(pack, hero, bodies, tape, fighting=bool(foes) or bool(fight), round_=fight.get("round", 0), first=fight.get("first", "party"), relaxed=relaxed,
                 injuries=world.house("rules.cwn_injuries", "kind"), start=fight.get("start", 0) + new, shaken=fight.get("shaken", False) and not new)


def scene(world, name: str, foes=()) -> tuple[list[dict], list[dict], list[dict]]:
    """(party members who can act with their options, everyone on the player's side, enemies), for choosing what members do."""
    table = seat(world.model_copy(deep=True), name, Tape(random.Random(0)), foes=foes)
    line = lambda b: {"id": b.id, "name": b.name, "share": b.hp / max(1, b.max_hp)}  # noqa: E731
    return [{**line(b), "options": o} for b in table.party if not b.is_hero and b.up and (o := table.member_options(b))], [line(b) for b in table.party], [line(b) for b in table.foes]


def give(world, person) -> NpcStats:
    if person.stats.cwn is None and world._atlas:
        world._atlas.numbers(world, person)
    if person.stats.cwn is None:
        person.stats.cwn = stats_for(person.name, person.role, person.threat)
        person.threat = person.threat or "ordinary"
    return person.stats.cwn


def weapon_names() -> dict[str, str]:
    pack, not_held = load(), {"grenade", "trap", "unarmed", "vehicle", "mounted"}
    return {n: k for n, k in pack.item_names.items() if (i := pack.items[k]).get("kind") == "Weapon" and i.get("damage") and i.get("skill") in ("shoot", "stab") and not not_held & set(i.get("tags") or [])}


def armed(world, person) -> bool:
    """Do their own numbers or belongings say what they fight with?"""
    npc = Npc("", person.name, give(world, person), load(), person.threat, person, "foes", world._atlas)
    return bool(person.world_card or npc.stats.damage or any(k != "own" for k in npc.weapons()))


def stats_for(name: str, role: str, threat: str) -> NpcStats:
    return from_block(block_for(load(), name, role, threat))


def from_block(b: dict) -> NpcStats:
    return NpcStats(level=b["hd"], hp=b["hp"], max_hp=b["hp"], defence=b["ranged_ac"], attack=b["attack"], dice={k: v for k, v in b.items() if k not in ("hd", "hp", "attack")})


def card_stats(rules: dict, threat: str) -> NpcStats:
    """The numbers written on a world card; what it leaves out is the usual for the threat."""
    return from_block(block_for(load(), str(rules.get("name") or ""), "", threat) | {k: v for k, v in rules.items() if v not in (None, "")})


def play(world, name: str, roll: dict, relaxed=False, rng: random.Random | None = None) -> list[dict]:
    """Plays the round in `roll["plan"]` with the dice in `roll["tape"]`, and fills in the result. Same tape, same result."""
    plan = roll["plan"]
    new_scene(world)
    tape = Tape(rng or random.SystemRandom(), roll.get("tape"))
    names = {k: i.name for k, i in world.inventory.items()}
    table = seat(world, name, tape, relaxed, plan.get("foes", []))
    hero, sheet = table.hero, table.hero.sheet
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
    if fought and not table.fighting and hero.up:
        for b in table.party:
            if not b.is_hero and not b.up:
                b.hp = 1
                table.say(f"{b.name} comes round, badly hurt", b)
    if table.beaten:
        sheet.dying = LAST_ROUND + 1  # the setting for defeat says what that means
    roll["tape"] = tape.rolled
    store(world, table)
    main = table.main or {"skill": "Turn", "dice": [], "die": 0, "edge": "none", "bonuses": [], "total": 0, "target": 0, "outcome": "failure" if table.failed else "success"}
    roll |= {k: v for k, v in main.items() if k != "ok"}
    roll |= {"kind": "turn", "events": table.events, "damage": table.taken, "damage_taken": table.taken, "in_fight": table.fighting, "hp": sheet.hp, "max_hp": sheet.max_hp, "level": sheet.level}
    roll.pop("initiative", None)
    if table.initiative:
        roll["initiative"] = table.initiative
    seated = {b.id for b in table.bodies}
    roll["bystanders"] = [p.name for k, p in world.characters.items() if p.here and p.alive and not p.companion and k not in seated and not (p.stats.cwn and p.stats.cwn.hp == 0)]
    roll["standing"] = [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.foes if b.up] if table.fighting else []
    roll["ended"] = fled
    roll["spent"] = [i for i in (names.get(k) for k in table.spent_items) if i]
    roll["struck"] = [b.id for b in table.bodies if not b.is_hero and (b.up or b.side == "party")]
    refresh(sheet, world.inventory)
    return [{"text": e["text"], "event": True, "character": e["target"] if e.get("target") in world.characters else "player"} for e in table.events if e.get("damage") or e.get("heal") or e.get("down")]


def store(world, table: Table) -> None:
    world.fight = {}
    if table.fighting:
        world.fight = {"round": table.round, "first": table.first, "start": table.start, "shaken": table.shaken, "foes": [
            {"id": b.id, "name": b.name, "threat": b.threat, **({"person": b.id} if b.person else {"stats": b.stats.model_dump()})} for b in table.foes if b.up]}
    world.fight_round = table.round if table.fighting else 0
    for b in table.bodies:
        if b.side == "gone" and b.person:
            b.person.here = False
        for e in b.effects:
            if "until" in e:
                e["ends"] = world.now + e.pop("until")
    for key in table.spent_items:
        if item := world.inventory.get(key):
            item.count -= 1
            if item.count < 1:
                del world.inventory[key]


def new_scene(world) -> bool:
    """What works once a scene is ready again after a quarter of an hour, or somewhere else."""
    sheet, was = world.sheet.cwn, world.sheet.cwn.used.get("time")
    if not world.fight and (was is None or world.now - was >= SCENE or sheet.place != world.location):
        sheet.used = {k: v for k, v in sheet.used.items() if not k.startswith(("scene:", "fight:"))} | {"time": world.now}
        sheet.place = world.location
        return True
    return False


def as_npc(sheet, items: dict, stats: NpcStats) -> str:
    """Fills in the numbers of a character from the library who travels along. Returns how dangerous they are."""
    hero = Hero("", sheet, items)
    way = hero.best()
    adds = hero.adds(way) if way else 0
    stats.level, stats.hp, stats.max_hp, stats.defence = sheet.level, sheet.max_hp, sheet.max_hp, hero.ranged_ac
    stats.attack = max(-5, min(50, hero.to_hit(way))) if way else 0
    stats.dice = {"name": sheet.class_name, "ranged_ac": hero.ranged_ac, "melee_ac": hero.melee_ac, "soak": hero.soak_most, "trauma_target": hero.trauma_target, "skill": max(hero.skills.values(), default=1), "save": hero.save("physical"), "morale": 11,
                  "weapon": way.name if way else "Fists", "damage": way.damage if way else "1d2", "adds": adds, "trauma_die": way.trauma_die if way else "", "trauma_rating": way.trauma if way else 1}
    if way and way.shock:
        stats.dice["shock"] = {"damage": way.shock, "ac": way.shock_ac}
    return "ordinary" if sheet.level < 2 else "trained" if sheet.level < 5 else "dangerous"


def best_attack(sheet, items: dict):
    hero = Hero("", sheet, items)
    return (hero.to_hit(w), f"{w.damage}{hero.adds(w):+d}" if hero.adds(w) else w.damage, 1, "") if (w := hero.best()) else None


def hit_die(sheet) -> int:
    return 6


def dead(sheet) -> bool:
    return sheet.hp == 0 and sheet.dying > LAST_ROUND


def spare(sheet) -> None:
    """The story lets them live after all."""
    sheet.dying, sheet.frail = 0, bool(sheet.hp)
    sheet.effects = []


def quest_done(sheet) -> None:
    sheet.xp += QUEST


def rest(world, name: str, kind: str, dice: int | None = None) -> str:
    """An hour to catch one's breath and use the medkit, or a night."""
    table = seat(world, name, Tape(random.SystemRandom()))
    hero, sheet = table.hero, table.hero.sheet
    before, notes = sheet.hp, []
    if not sheet.hp:
        table.wake()
    kit = any("medkit" in i.name.casefold() or "med kit" in i.name.casefold() for i in world.inventory.values())
    if kit:
        for body in table.party:
            for _ in range(AID):
                if body.hp < body.max_hp:
                    table.first_aid(body, quiet=True)
    if sheet.frail and kit and not sheet.used.get("day:frail"):
        sheet.used["day:frail"] = 1
        if table.check("heal", 10)["ok"]:
            sheet.frail = False
            notes.append("Frailty treated")
    if kind == "long":
        if not sheet.frail and not any(w in hero.hurts for w in ("internal damage", "torn apart")):
            sheet.hp = min(sheet.max_hp, sheet.hp + sheet.level)
        for b in table.party:
            if not b.is_hero:
                b.stats.hp = min(b.max_hp, b.hp + b.level)
                b.used["strain"] = max(0, b.used.get("strain", 0) - 1)
        sheet.strain = max(0, sheet.strain - 1)
        nights = sheet.used.get("frail", 0) + 1 if sheet.frail else 0
        if nights >= 7:
            sheet.frail, nights = False, 0
        sheet.used = {k: v for k, v in {"frail": nights, "filter": max(0, sheet.used.get("filter", 0) - 1)}.items() if v}
    else:
        sheet.used = {k: v for k, v in sheet.used.items() if not k.startswith(("scene:", "fight:"))}
        if not sheet.used.get("day:refreshed"):  # new exploits for the deck, once a day
            sheet.used.pop("day:access", None)
            sheet.used["day:refreshed"] = 1
    refresh(sheet, world.inventory)
    return ". ".join([f"Regained {max(0, sheet.hp - before)} hit points", *notes])


def night(world) -> int:
    return 480


def after_story(world) -> list[str]:
    """The story may have changed what they wear or carry, and time went by. Returns what has run out."""
    if world.fight and not world.fight["foes"]:  # the last enemy changed sides
        table = seat(world, "", Tape(random.Random(0)))
        table.finish_fight()
        store(world, table)
    sheet, ended = world.sheet.cwn, []
    for holder in [sheet, *(p.stats.cwn for p in world.characters.values() if p.stats.cwn)]:
        over = [e for e in holder.effects if e.get("ends") is not None and e["ends"] <= world.now]
        holder.effects[:] = [e for e in holder.effects if e not in over]
        if any(e["id"] == "avalanche" for e in over):
            holder.temp_hp = 0
        ended += [e["name"] for e in over if holder is sheet]
    new_scene(world)
    refresh(sheet, world.inventory)
    return ended


