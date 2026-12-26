"""Characters kept outside any story. A story always plays its own copy."""
import random
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, model_validator

from .reversal import edits
from .rules import RULE_SETS, Mode, NpcStats
from .systems import DRAFTS, ENGINES, built, engine
from .world import Item, Person, PlayerDetails, Sheets, World, change, new_id, sheet_under

FORMAT, VERSION = "storyteller-character", 1


class Saved(BaseModel):
    """One character, complete enough to play in any story."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: str = ""
    details: PlayerDetails = Field(default_factory=PlayerDetails)
    rules_mode: Mode = "simple_d20"
    sheet: Sheets = Field(default_factory=Sheets)
    inventory: dict[str, Item] = {}
    money: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def can_be_built(self):
        """Checked before anything is saved, or a damaged file would leave a character that can't be opened."""
        for mode, rules in ENGINES.items():
            if (sheet := getattr(self.sheet, mode)).class_id:
                try:
                    DRAFTS[mode].check_ids(sheet)
                    rules.refresh(sheet.model_copy(deep=True), self.inventory)
                except (LookupError, TypeError, AttributeError, ValueError) as exc:
                    raise ValueError("this character is damaged or was made with other rules") from exc
        return self

    def rested(self) -> "Saved":
        """As they start a story: healed, with everything unspent."""
        made = self.model_copy(deep=True)
        made.details.wears = ""
        for mode in RULE_SETS:
            sheet = getattr(made.sheet, mode)
            sheet.hp, sheet.conditions = sheet.max_hp, []
            if mode in ENGINES and sheet.class_id:
                ENGINES[mode].start_fresh(sheet, made.inventory)
        return made


def of_story(story: dict) -> Saved:
    world = World(**story["state"])
    return Saved(name=story["player"]["name"], description=story["player"]["description"], details=world.player.model_copy(update={"earlier": {}}), rules_mode=world.rules_mode, sheet=world.sheet,
                 inventory=world.inventory, money=world.money)


def put_in(world: World, saved: Saved, library_id: str = "") -> None:
    """The player's character becomes this one."""
    made = saved.rested()
    if made.rules_mode != world.rules_mode and not (world.rules_mode in ENGINES and getattr(made.sheet, world.rules_mode).class_id):
        setattr(made.sheet, world.rules_mode, sheet_under({"sheet": made.sheet.model_dump(), "rules_mode": made.rules_mode, "stats_mode": made.rules_mode}, world.rules_mode))
    world.sheet, world.inventory, world.money, world.player = made.sheet, made.inventory, made.money, made.details
    world.library_id = library_id
    world.dead, world.fight, world.fight_round, world.foe, world.pending_roll, world.milestones = False, {}, 0, "", None, 0


def as_companion(world: World, saved: Saved) -> str:
    """The same character as someone who travels along. Returns the id of the card."""
    made = saved.rested()
    details = made.details
    looks = details.looks or saved.description
    person = Person(name=made.name, role="adventurer", looks=looks, usual_clothes=details.usual_clothes, clothes_apart=details.clothes_apart, personality=details.personality, goals=details.goals, secrets=details.secrets, faction=details.faction,
                    companion=True, loyalty=80, here=True, edited=True, relationship=30, threat="ordinary", inventory=made.inventory, location=world.location)
    key = new_id()
    world.characters[key] = person
    if made.rules_mode == "none":
        words = made.sheet.none
        person.about = ". ".join(f"{label}: {text}" for label, text in (("Good at", words.good_at), ("Bad at", words.bad_at)) if text)
        return key
    sheet = getattr(made.sheet, made.rules_mode)
    threat = "ordinary" if sheet.level < 2 else "trained" if sheet.level < 7 else "dangerous"
    stats = NpcStats.for_threat(made.rules_mode, threat)
    stats.level, stats.hp, stats.max_hp = sheet.level, sheet.max_hp, sheet.max_hp
    if made.rules_mode in ("opend6", "cwn"):
        threat = ENGINES[made.rules_mode].as_npc(sheet, made.inventory, stats)
    elif made.rules_mode == "simple_d20":
        stats.attack = max(stats.attack, sheet.skills.get("Fighting", 0), sheet.skills.get("Shooting", 0))
    else:
        trained = sheet.level + 2 if made.rules_mode == "pf2e" else sheet.proficiency
        stats.defence, stats.attack = sheet.armor_class, trained + max(sheet.modifier("strength"), sheet.modifier("dexterity"))
        if sheet.class_id:
            best = ENGINES[made.rules_mode].best_attack(sheet, made.inventory)
            if best:
                stats.attack, stats.damage, stats.attacks, stats.damage_type = best
    person.role, person.threat = person.role if made.rules_mode == "simple_d20" else sheet.class_name, threat
    setattr(person.stats, made.rules_mode, stats)
    return key


# --- levels ---

SIMPLE_HP, SIMPLE_POINTS = 3, 2


def ready(world: World, leveling: str) -> bool:
    if world.rules_mode == "none":
        return False
    sheet = getattr(world.sheet, world.rules_mode)
    if world.rules_mode == "opend6":  # no levels: Character Points can be spent at any time
        return sheet.character_points > 0
    if sheet.level >= (10 if world.rules_mode == "cwn" else 20):
        return False
    if leveling == "experience" and built(world):
        return sheet.xp >= engine(world).XP[sheet.level]
    return world.milestones > 0


def level_up(world: World, choices: dict, skills: dict[str, int], roll_hp: bool, anything: bool, dice: random.Random) -> dict:
    """Gains one level. Returns the line for the history, which also undoes it."""
    before = world.model_dump()
    mode = world.rules_mode
    if mode == "none":
        raise ValueError("There are no levels in a story without a game system.")
    if mode == "opend6":
        raise ValueError("OpenD6 has no levels. Improve single skills with Character Points instead.")
    sheet = getattr(world.sheet, mode)
    if built(world):
        new = sheet.model_copy(deep=True)
        new.choices = choices or new.choices
        roll = dice.randint(1, engine(world).hit_die(sheet)) if roll_hp and mode in ("dnd5e", "cwn") else None
        setattr(world.sheet, mode, DRAFTS[mode].level_up(sheet, new, world.inventory, roll, anything))
    elif mode == "simple_d20":
        if sheet.level >= 20:
            raise ValueError("Level 20 is the highest there is.")
        gained = {k: v - sheet.skills.get(k, 0) for k, v in skills.items()}
        if not anything and (any(v < 0 for v in gained.values()) or sum(gained.values()) > SIMPLE_POINTS):
            raise ValueError(f"A new level gives {SIMPLE_POINTS} points for skills.")
        sheet.level += 1
        sheet.skills = {**sheet.skills, **{k: min(10, v) for k, v in skills.items() if k in sheet.skills}}
        sheet.max_hp += SIMPLE_HP
        sheet.hp += SIMPLE_HP
    else:
        raise ValueError("Make the character by the rules first; then they can gain levels.")
    world.milestones = max(0, world.milestones - 1)
    return own_line(f"Reached level {getattr(world.sheet, mode).level}", before, world)


def own_line(text: str, before: dict, world: World, person: str = "") -> dict:
    """Something the player did between turns. It is kept when the turn is told anew. `person`: whose card it is about."""
    mine = lambda path: path[:2] == ["characters", person] if person else path[0] in ("sheet", "milestones", "inventory", "money")  # noqa: E731
    made = [e for e in edits(before, world.model_dump()) if mine(e[0])]
    return {**change(text, character=person or "player"), "own": True, "edits": made}
