"""OpenD6 between the saved world and the table: seats everyone, plays a round, and writes the result back.
The same functions as five/play.py, so the rest of the app doesn't need to know which rules are played."""
import random

from ..five.dice import Tape
from ..rules import NpcStats
from .dice import code
from .menu import menu as menu
from .pack import load
from .people import ATTRIBUTES, CONDITIONS as CONDITIONS, WHOLE, Hero, Npc
from .table import Table

MODE, NAME = "opend6", "OpenD6 Star Wars"
DIFFICULTY = {"easy": 8, "medium": 13, "hard": 18, "very hard": 23}  # the middle of what the rules call Easy to Very Difficult
HARM = {"minor": "2D", "serious": "4D", "deadly": "6D"}
WORTH = {"none": 0, "helps": 3, "hinders": -3, "hinders a lot": -6}
XP = [0] * 20
QUEST = 6  # Character Points for a finished quest; the rules give 5 to 10 for an adventure
DAY_POINTS = 30


def difficulty(name: str, level: int) -> int:
    return DIFFICULTY[name]


def narrated(pack) -> list[dict]:
    """What the app doesn't work out by itself. The narrator has to respect the text."""
    from .menu import APP
    return [{"name": "Special abilities", "whole": sorted(o["name"] for o in pack.options.values() if o["kind"] == "ability" and o["name"] not in APP), "part": []},
            {"name": "Advantages and disadvantages", "whole": sorted({o["name"] for o in pack.options.values() if o["kind"] != "ability"}), "part": []},
            {"name": "Space flight and vehicles", "whole": ["Chases, ship combat and travel use skill rolls, and the narrator tells the rest"], "part": []}]


def known(sheet) -> bool:
    """Every sheet of these rules has dice for everything, also one that nobody has worked on yet."""
    return True


def body_points(world) -> bool:
    return world.house("rules.d6_damage", "wounds") == "body"


def hero_of(world, name: str) -> Hero:
    hero = Hero(name, world.sheet.opend6, world.inventory, load(), world._atlas, body_points(world))
    count_health(hero)
    return hero


def whole(hero: Hero) -> int:
    """The most body points: 20 and what a roll of Strength brings on average."""
    return 20 + round(hero.total("strength") // 3 * 3.5) + hero.total("strength") % 3 if hero.body_points else WHOLE


def count_health(hero: Hero) -> None:
    sheet, most = hero.sheet, whole(hero)
    if sheet.max_hp != most:
        share = sheet.hp / max(1, sheet.max_hp)
        sheet.hp, sheet.max_hp = max(1, round(share * most)) if share else 0, most


def refresh(sheet, items: dict, counts_points: bool | None = None) -> None:
    """Writes the worked-out numbers onto the sheet, where the rest of the app reads them. `counts_points`: None keeps the way of counting."""
    pack = load()
    hero = Hero("", sheet, items, pack, None, sheet.max_hp != WHOLE if counts_points is None else counts_points)
    count_health(hero)
    if sheet.class_id in pack.careers and sheet.class_id != "custom":
        sheet.class_name = pack.careers[sheet.class_id]["name"]
    sheet.level = min(20, 1 + sheet.earned // DAY_POINTS)
    if sheet.hp:
        sheet.wound = hero.wound


def start_fresh(sheet, items: dict) -> None:
    sheet.wound, sheet.dying, sheet.effects, sheet.used = 0, 0, [], {}
    refresh(sheet, items)
    sheet.hp = sheet.max_hp


def seat(world, name: str, tape: Tape, relaxed=False, foes=()) -> Table:
    """A table with everyone who takes part. `foes`: new enemies as {id, name, threat, count}."""
    pack, points, atlas = load(), body_points(world), world._atlas
    hero = hero_of(world, name)
    bodies = [hero]
    npc = lambda id_, called, stats, threat, person=None, side="foes": bodies.append(Npc(id_, called, stats, pack, threat, person, side, atlas, points))  # noqa: E731
    for key, person in world.characters.items():
        if person.here and person.alive and person.companion:
            npc(key, person.name, give(world, person), person.threat, person, "party")
    fight = world.fight
    for f in fight.get("foes", []):
        if person := world.characters.get(f.get("person", "")):
            npc(f["id"], person.name, give(world, person), person.threat, person)
        elif not f.get("person"):
            npc(f["id"], f["name"], NpcStats(**f["stats"]), f.get("threat", ""))
    here = {b.id for b in bodies}
    for f in foes:
        if f["id"] not in here:
            person = world.characters.get(f["id"])
            npc(f["id"], f["name"], give(world, person) if person else NpcStats(**f["stats"]), f.get("threat", ""), person)
    return Table(pack, hero, bodies, tape, fighting=bool(foes) or bool(fight), round_=fight.get("round", 0), first=fight.get("first", "party"), relaxed=relaxed, unskilled=int(world.house("rules.d6_unskilled", "3")))


def scene(world, name: str, foes=()) -> tuple[list[dict], list[dict], list[dict]]:
    """(party members who can act with their options, everyone on the player's side, enemies), for choosing what members do."""
    table = seat(world.model_copy(deep=True), name, Tape(random.Random(0)), foes=foes)
    line = lambda b: {"id": b.id, "name": b.name, "share": b.hp / max(1, b.max_hp)}  # noqa: E731
    return [{**line(b), "options": o} for b in table.party if not b.is_hero and b.up and (o := table.member_options(b))], [line(b) for b in table.party], [line(b) for b in table.foes]


def give(world, person) -> NpcStats:
    if person.stats.opend6 is None and world._atlas:
        world._atlas.numbers(world, person)
    if person.stats.opend6 is None:
        person.stats.opend6 = stats_for(person.name, person.role, person.threat)
        person.threat = person.threat or "ordinary"
    return person.stats.opend6


def weapon_names() -> dict[str, str]:
    pack = load()
    return {n: k for n, k in pack.item_names.items() if (i := pack.items[k]).get("kind") == "Weapon" and i.get("damage") and i.get("skill") in ("firearms", "melee combat", "missile weapons")}


def armed(world, person) -> bool:
    return Npc("", person.name, give(world, person), load(), person.threat, person, "foes", world._atlas).armed


def stats_for(name: str, role: str, threat: str) -> NpcStats:
    return NpcStats.for_threat(MODE, threat)


def card_stats(rules: dict, threat: str) -> NpcStats:
    """The numbers written on a world card."""
    stats = NpcStats.for_threat(MODE, threat)
    stats.dice = {k: rules[k] for k in ("attributes", "skills", "strength_damage", "attack", "damage", "armor", "scale", "body_points", "move") if rules.get(k)}
    body = Npc("", "", stats.model_copy(deep=True), load(), threat)
    way = body.best()
    stats.attack = min(50, body.total(way.skill)) if way else 0
    return stats


def play(world, name: str, roll: dict, relaxed=False, rng: random.Random | None = None) -> list[dict]:
    """Plays the round in `roll["plan"]` with the dice in `roll["tape"]`, and fills in the result. Same tape, same result."""
    plan = roll["plan"]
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
                b.hp, b.noted = 1, 3
                table.say(f"{b.name} comes round, badly hurt", b)
    roll["tape"] = tape.rolled
    store(world, table)
    main = table.main or {"skill": "Turn", "dice": [], "die": 0, "edge": "none", "bonuses": [], "total": 0, "target": 0, "outcome": "failure" if table.failed else "success"}
    roll |= {k: v for k, v in main.items() if k != "ok"}
    roll |= {"kind": "turn", "events": table.events, "damage": table.taken, "damage_taken": table.taken, "in_fight": table.fighting, "hp": sheet.hp, "max_hp": sheet.max_hp, "level": sheet.level, "health": health_of(hero)}
    roll.pop("initiative", None)
    if table.initiative:
        roll["initiative"] = table.initiative
    seated = {b.id for b in table.bodies}
    roll["bystanders"] = [p.name for k, p in world.characters.items() if p.here and p.alive and not p.companion and k not in seated and not (p.stats.opend6 and p.stats.opend6.hp == 0)]
    roll["standing"] = [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.foes if b.up] if table.fighting else []
    roll["ended"] = fled
    roll["spent"] = [i for i in (names.get(k) for k in table.spent_items) if i]
    roll["struck"] = [b.id for b in table.bodies if not b.is_hero and (b.up or b.side == "party")]
    changes = [{"text": e["text"], "event": True, "character": e["target"] if e.get("target") in world.characters else "player"} for e in table.events if e.get("damage") or e.get("heal") or e.get("down")]
    if table.points:
        changes.append({"text": f"{table.points} Character Point{'s' if table.points > 1 else ''}", "character": "player"})
    return changes


def health_of(hero: Hero) -> str:
    from .people import WOUNDS
    return f"{hero.hp} of {hero.max_hp} body points" if hero.body_points else WOUNDS[hero.wound]


def store(world, table: Table) -> None:
    sheet = table.hero.sheet
    world.fight = {}
    if table.fighting:
        world.fight = {"round": table.round, "first": table.first, "foes": [
            {"id": b.id, "name": b.name, "threat": b.threat, **({"person": b.id} if b.person else {"stats": b.stats.model_dump()})} for b in table.foes if b.up]}
    world.fight_round = table.round if table.fighting else 0
    sheet.character_points += table.points
    for key in table.spent_items:
        if item := world.inventory.get(key):
            item.count -= 1
            if item.count < 1:
                del world.inventory[key]


def as_npc(sheet, items: dict, stats: NpcStats) -> str:
    """Fills in the numbers of a character from the library who travels along. Returns how dangerous they are."""
    hero = Hero("", sheet, items, load())
    top = max((hero.total(s) for s in hero.totals), default=9)
    way = hero.best()
    stats.dice = {"attributes": {a: code(hero.total(a)) for a in ATTRIBUTES}, "skills": {s: code(hero.total(s)) for s in hero.totals}, "armor": code(hero.worn + hero.resist), "strength_damage": code(hero.strength_damage)}
    stats.attack = min(50, hero.total(way.skill)) if way else 0
    return "ordinary" if top < 12 else "trained" if top < 18 else "dangerous"


def dead(sheet) -> bool:
    return sheet.hp == 0 and sheet.wound >= 6


def spare(sheet) -> None:
    """The story lets them live after all."""
    sheet.dying, sheet.wound = 0, 3 if sheet.hp else 6
    sheet.effects = []


def quest_done(sheet) -> None:
    """A finished quest brings Character Points, and every skill can be improved again."""
    sheet.character_points += QUEST
    sheet.improved = []


def rest(world, name: str, kind: str, dice: int | None = None) -> str:
    """An hour to catch one's breath, or a night: one roll of Strength against the wounds."""
    table = seat(world, name, Tape(random.SystemRandom()))
    hero, sheet = table.hero, table.hero.sheet
    before = sheet.hp
    bacta = hero.has("bacta")
    sheet.effects[:] = [e for e in sheet.effects if e.get("until_rest") and kind == "short"]
    if kind == "long" and sheet.hp < sheet.max_hp:
        got = table.sum(hero.total("strength") + hero.healing + 3 + (bacta["healing"] if bacta else 0))  # a day of rest gives a die more
        if hero.body_points or got >= 6:
            table.mend(hero, got)
    return f"Regained {sheet.hp - before} hit points"


def night(world) -> int:
    return 480


def after_story(world) -> list[str]:
    """The story may have changed what they wear or carry."""
    if world.fight and not world.fight["foes"]:  # the last enemy changed sides
        table = seat(world, "", Tape(random.Random(0)))
        table.finish_fight()
        store(world, table)
    refresh(world.sheet.opend6, world.inventory, body_points(world))
    return []
