"""Pathfinder between the saved world and the table: seats everyone, plays a round, and writes the result back.
The same functions as five/play.py, so the rest of the app doesn't need to know which rules are played."""
import random
import re

from ..rules import NpcStats
from ..five.dice import Tape
from .bodies import CONDITIONS as CONDITIONS, Creature, Hero
from .build import SHORT, SKILLS, XP, handled
from .menu import menu as menu
from .ops import Game, spell_kind
from .pack import load

MODE, NAME = "pf2e", "Pathfinder 2e"
DARK = re.compile(r"\b(dark\w*|dim|night|black|gloom\w*|dusk|moonl\w+|starl\w+|candle\w*|torch\w*)\b", re.I)
DIFFICULTY = {"easy": 10, "medium": 15, "hard": 20, "very hard": 25}
HARM = {"minor": "1d6", "serious": "2d8", "deadly": "4d8"}
WORTH = {"none": 0, "helps": 1, "hinders": -1, "hinders a lot": -2}
KINDS = {"attack": "Attacks", "spell": "Spells", "ability": "Abilities", "item": "Things to use", "basic": "Anyone can"}
QUEST = 250  # experience for a finished quest: a quarter of a level


def difficulty(name: str, level: int) -> int:
    """What is very hard for a beginner no longer is for a master."""
    return DIFFICULTY[name] + (max(0, level - 4) // 2 if name in ("hard", "very hard") else 0)


def narrated(pack) -> list[dict]:
    """What the app doesn't work out by itself. The narrator has to respect the text."""
    out = []
    for name, group in (("Class abilities", pack.features), ("Feats", pack.feats), ("Spells", pack.spells)):
        found = sorted({x["name"] for id_, x in group.items() if (not spell_kind(pack, id_) if name == "Spells" else handled(x) == "story")})
        out.append({"name": name, "whole": found[:4000], "part": []})
    return out


def known(sheet) -> bool:
    return bool(sheet.class_id) and sheet.class_id in load().classes


def hero_of(world, name: str) -> Hero:
    return Hero("player", name, world.sheet.pf2e, world.inventory, load())


def refresh(sheet, items: dict) -> None:
    """Writes the worked-out numbers onto the sheet, where the rest of the app reads them."""
    if not known(sheet):
        return
    hero = Hero("player", "", sheet, items, load())
    build = hero.build
    before = sheet.max_hp
    sheet.class_name = build.cls["name"]
    sheet.abilities = {SHORT[a]: max(-5, min(10, v)) for a, v in build.attributes.items()}
    sheet.max_hp = max(1, min(999, hero.max_hp))
    sheet.armor_class = max(5, min(60, hero.ac()))
    sheet.skills = [s.capitalize() for s in SKILLS if build.ranks.get(s)]
    if sheet.max_hp > before and sheet.hp == before:
        sheet.hp = sheet.max_hp
    sheet.hp = min(sheet.hp, sheet.max_hp)


def start_fresh(sheet, items: dict) -> None:
    """A new character: full hit points and everything unspent."""
    refresh(sheet, items)
    sheet.hp, sheet.temp_hp, sheet.dying, sheet.hero_points = sheet.max_hp, 0, 0, 1
    sheet.used, sheet.effects, sheet.auto_off = {}, [], []
    sheet.xp = max(sheet.xp, XP[sheet.level - 1])


def seat(world, name: str, tape: Tape, relaxed=False, foes=()) -> Game:
    """A table with everyone who takes part. `foes`: new enemies as {id, name, threat, count}."""
    pack = load()
    hero = hero_of(world, name)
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
    here = {b.id for b in bodies}
    for f in foes:
        if f["id"] not in here:
            person = world.characters.get(f["id"])
            stats = give(world, person) if person else NpcStats(**f["stats"])
            bodies.append(Creature(f["id"], f["name"], stats, pack, f.get("threat", ""), person))
    place = world.place
    night_time = not 6 * 60 <= world.minutes < 20 * 60
    dark = bool(DARK.search(place.light)) if place and place.light else night_time
    return Game(pack, hero, bodies, tape, fighting=bool(foes) or bool(fight), round_=fight.get("round", 0), first=fight.get("first", "party"), now=world.now, dark=dark, relaxed=relaxed)


def scene(world, name: str, foes=()) -> tuple[list[dict], list[dict], list[dict]]:
    """(party members who can act with their options, everyone on the player's side, enemies), for choosing what members do."""
    table = seat(world.model_copy(deep=True), name, Tape(random.Random(0)), foes=foes)
    line = lambda b: {"id": b.id, "name": b.name, "share": b.hp / max(1, b.max_hp)}  # noqa: E731
    mates = [b for b in table.bodies if b.side == "party"]
    return [{**line(b), "options": o} for b in mates if not b.is_hero and b.person and b.person.companion and b.hp > 0 and (o := table.member_options(b))], [line(b) for b in mates], [line(b) for b in table.foes]


def give(world, person) -> NpcStats:
    """Numbers for someone: those of the creature in the rules they are, else the usual for their threat."""
    if person.stats.pf2e is None and world._atlas:
        world._atlas.numbers(world, person)
    if person.stats.pf2e is None:
        person.stats.pf2e = stats_for(person.name, person.role, person.threat)
        person.threat = person.threat or "ordinary"
    return person.stats.pf2e


def weapon_names() -> dict[str, str]:
    pack = load()
    plain = {i["name"].casefold(): k for k, i in pack.items.items() if i.get("weapon") and i.get("level", 0) <= 0 and not {"magical", "alchemical"} & set(i.get("traits", [])) and "(" not in i["name"]}
    return plain | {n: plain[known] for n, known in {"sword": "longsword", "axe": "battle axe", "bow": "shortbow", "knife": "dagger", "hammer": "warhammer", "pistol": "flintlock pistol", "musket": "flintlock musket"}.items() if known in plain}


def armed(world, person) -> bool:
    """Do their own numbers say what they fight with?"""
    stats = give(world, person)
    return bool(stats.damage or stats.monster)


def stats_for(name: str, role: str, threat: str) -> NpcStats:
    pack = load()
    if key := pack.find_monster(name, role):
        m = pack.monsters[key]
        return NpcStats(level=max(-1, min(30, m["level"])), hp=min(9999, m["hp"]), max_hp=min(9999, m["hp"]), defence=min(60, m["ac"]), attack=max([0, *(min(50, s["bonus"]) for s in m["strikes"])]), monster=key, kind=next((t for t in m["traits"] if t in ("humanoid", "animal", "undead", "beast", "dragon", "fiend", "construct", "giant", "fey", "ooze", "plant", "elemental")), ""))
    return NpcStats.for_threat(MODE, threat)


def expire(world) -> list[str]:
    """Effects whose time is up. Counted by the clock of the story."""
    gone = []
    for effects in [world.sheet.pf2e.effects, *(p.stats.pf2e.effects for p in world.characters.values() if p.stats.pf2e)]:
        for e in list(effects):
            if e.get("until") is not None and world.now >= e["until"]:
                effects.remove(e)
                if not e.get("hidden") and not e.get("quiet"):
                    gone.append(e["name"])
    return gone


def play(world, name: str, roll: dict, relaxed=False, rng: random.Random | None = None) -> list[dict]:
    """Plays the round in `roll["plan"]` with the dice in `roll["tape"]`, and fills in the result. Same tape, same result."""
    plan = roll["plan"]
    tape = Tape(rng or random.SystemRandom(), roll.get("tape"))
    ended = expire(world)
    names = {k: i.name for k, i in world.inventory.items()}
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
            if not b.is_hero and b.person and b.person.companion and b.hp == 0:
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
    seated = {b.id for b in table.bodies}
    roll["bystanders"] = [p.name for k, p in world.characters.items() if p.here and p.alive and not p.companion and k not in seated and not (p.stats.pf2e and p.stats.pf2e.hp == 0)]
    roll["standing"] = [{"id": b.id, "name": b.name, "hp": b.hp, "max_hp": b.max_hp} for b in table.foes] if table.fighting else []
    roll["ended"] = fled
    roll["spent"] = [i for i in (names.get(k) for k in table.spent_items) if i]
    roll["struck"] = [b.id for b in table.bodies if not b.is_hero and (b.hp > 0 or b.side == "party")]
    changes = [{"text": e["text"], "event": True, "character": e["target"] if e.get("target") in world.characters else "player"} for e in table.events if e.get("damage") or e.get("heal") or e.get("down")]
    if table.xp:
        changes.append({"text": f"{table.xp} experience points", "character": "player"})
    return changes


def store(world, table: Game) -> None:
    sheet = table.hero.sheet
    world.fight = {}
    if table.fighting:
        world.fight = {"round": table.round, "first": table.first, "foes": [
            {"id": b.id, "name": b.name, "threat": b.threat, **({"person": b.id} if b.person else {"stats": b.stats.model_dump()})} for b in table.bodies if b.side == "foes" and b.hp > 0]}
    world.fight_round = table.round if table.fighting else 0
    sheet.xp += table.xp
    for key in table.spent_items:
        if item := world.inventory.get(key):
            item.count -= 1
            if item.count < 1:
                del world.inventory[key]


def best_attack(sheet, items: dict) -> tuple[int, str, int, str] | None:
    """(to hit, damage, how many, type) of what they hit hardest with, for a companion's card."""
    hero = Hero("player", "", sheet, items, load())
    table = Game(load(), hero, [hero], Tape(random.Random(0)))
    w = table.best_weapon(hero)
    return (sum(p["value"] for p in hero.to_hit(w, set())), hero.shown(w), 2, w.type) if w else None


def dead(sheet) -> bool:
    return sheet.dying >= 4


def spare(sheet) -> None:
    """The story lets them live after all."""
    sheet.dying = 0
    sheet.effects[:] = [e for e in sheet.effects if not set(e.get("cond", {})) & {"dying", "unconscious"}]


def quest_xp(level: int) -> int:
    return QUEST if level < 20 else 0


def rest(world, name: str, kind: str, dice: int | None = None) -> str:
    """An hour of tending wounds, or a night's sleep."""
    table = seat(world, name, Tape(random.SystemRandom()))
    got = table.short_rest(table.hero) if kind == "short" else table.long_rest(table.hero)
    store(world, table)
    refresh(table.hero.sheet, world.inventory)
    return f"Regained {got} hit points"


def night(world) -> int:
    """Minutes a long rest takes."""
    return 480


def after_story(world) -> list[str]:
    """The story may have changed what they wear or carry, and time went by. Returns what has run out."""
    if world.fight and not world.fight["foes"]:  # the last enemy changed sides
        table = seat(world, "", Tape(random.Random(0)))
        table.finish_fight()
        store(world, table)
    ended = expire(world)
    refresh(world.sheet.pf2e, world.inventory)
    return ended
