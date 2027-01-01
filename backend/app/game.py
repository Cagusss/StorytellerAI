"""One turn of play: judge, roll, tell, record. The dice decide before the narrator writes a word."""
import logging
import random
import re

from pydantic import BaseModel, Field, create_model

from .cards import brief, clothes_now, looks_now, setting, story_brief
from . import bonds, chance, facts, offers, party, referee, restrictions, unshared, whereabouts
from .llm import LLMError
from .matter import as_read, in_use, settled
from .memory import in_play
from .roles import Roles
from .rules import ABILITIES, D6_FOR, D6_SKILLS, INFLUENCE, RULE_SETS, SIMPLE_SKILLS, SKILL_NAMES, CwnSheet, D6Sheet, FiveSheet, Judgement, PfSheet, Rules, SimpleSheet, bring_back
from .settings import Values
from .speech import Heard, asks, moods, numbered, only_talk, speakers
from .systems import built, engine
from .world import DEATH, LIVING, UPDATER, WOUNDS_COUNTED, WOUNDS_TOLD, BondUpdate, Fate, LivingBondUpdate, LivingUpdate, Person, World, WorldUpdate, apply_update, change, find_person, meet, new_id, plain, world_of

log = logging.getLogger("storyteller.game")

JUDGE = """You are the referee of a role-playing game. Decide whether the player's action needs a dice roll. You don't decide the result.

{frequency}
Never roll for talk without stakes, looking around, or things anyone could do.
When a roll is needed:
- skill: exactly one name from this list: {names}
- difficulty: easy, medium, hard or very hard, for a capable person in these circumstances
- edge: advantage or disadvantage only for a clear reason in the scene
- surroundings: whether the recorded weather, light, terrain or hazards help or hinder this very action. Count them here, not in difficulty or edge
- attack, target, threat, weapon: when the player attacks someone, or someone attacks them. Trying to wound someone always needs a roll
- danger: the physical harm the player risks right now by failing, or from an enemy: none, minor, serious or deadly"""

FOE_HARM = {"": "minor", "ordinary": "minor", "trained": "minor", "dangerous": "serious", "monstrous": "deadly"}

SIMPLE_MOVES = [{"id": "attack", "name": "attack", "target": "enemy"}, {"id": "protect", "name": "stand in front of someone and take the blow meant for them", "target": "ally"},
                {"id": "dodge", "name": "only defend themselves", "target": ""}, {"id": "fall_back", "name": "get out of reach", "target": ""}]


def limits(values: Values) -> tuple[int, int]:
    return values["party.join_at"], values["party.size"]


FREQUENCY = {
    "important": "Roll only when the action could really fail and failing would matter to the story.",
    "often": "Roll whenever the outcome is uncertain and failing would change something. Reading what is in plain sight, asking a question and looking around are never uncertain.",
}


class Game:
    def __init__(self, roles: Roles, dice: random.Random | None = None):
        self.roles, self.dice = roles, dice
        self.rules = {mode: kind(dice) for mode, kind in RULE_SETS.items()}

    async def decide(self, story: dict, world: World, values: Values, kind: str, text: str, uses: list[dict] | None = None, minds: dict | None = None) -> tuple[dict | None, str]:
        """Returns (roll or None, a note when judging didn't work). `uses` comes from the actions window."""
        if world.rules_mode == "none":  # the narrator judges
            world.pending_roll = None
            return None, ""
        rules, sheet = self.rules[world.rules_mode], world.current_sheet
        if world.pending_roll:
            roll, world.pending_roll = world.pending_roll, None
            return roll, ""
        if built(world) and (kind in ("do", "say") or uses):
            return await self._decide_built(story, world, values, kind, text, uses, minds)
        if values["rules.rolls"] == "off" or kind not in ("do", "say"):
            return None, ""
        if rules.dying and sheet.hp == 0:
            return rules.death_save(sheet), ""
        recent = "\n".join(t["text"] for t in story["turns"][-3:-1])[-2500:]
        try:
            judgement = await self.roles.ask(
                story["id"],
                JUDGE.format(frequency=FREQUENCY[values["rules.rolls"]], names=", ".join(rules.names)) + (restrictions.NO_ROLL if bonds.on(world) else ""),
                f"State:\n{story_brief(story, world, values['world.card_budget'], limits(values), min(700, values['world.lore_budget'])).text}\n\nStory so far:\n{recent}\n\n"
                f"The player {'says' if kind == 'say' else 'does'}: {text}",
                Judgement, 300,
            )
        except LLMError as exc:
            log.warning("Judging failed: %s", exc)
            return None, "The helper model couldn't judge this action, so nothing was rolled."
        if judgement.skill.casefold() not in INFLUENCE and not judgement.attack and not judgement.enemy_attacks and asks(kind, text):
            judgement.needs_roll = False
        known = find_person(world, judgement.target) if judgement.target.strip() else world.foe or None
        if judgement.helpless and known in world.characters and world.characters[known].alive and not world.characters[known].companion:
            if not judgement.attack:  # nobody goes on fighting someone who gave up
                world.fight_round, world.foe = 0, ""
                if not judgement.needs_roll:
                    return None, ""
            else:
                person = world.characters[known]
                hp = world.give_stats(person.model_copy(deep=True), person.threat or judgement.threat).hp
                return {"kind": "finish", "in_fight": False, "damage": 0, "dealt": hp, "against": {"id": known, "name": person.name, "threat": person.threat or "ordinary"}}, ""
        if not judgement.needs_roll:
            if not judgement.in_fight:
                world.fight_round, world.foe = 0, ""
                return None, ""
            # The player only gives orders or waits, but the others go on fighting.
            person = world.characters.get(world.foe)
            if not person or not person.alive or person.companion or not (foe := world.stats_of(person)) or not foe.hp or not party.members(world, here=True):
                return None, ""
            roll = {"kind": "party", "in_fight": True, "damage": 0, "against": {"id": world.foe, "name": person.name, "threat": person.threat or "ordinary"}}
            await self._party_round(story, world, values, text, roll, foe, minds)
            return (roll, "") if roll.get("party") else (None, "")
        if not (place := world.place) or not any((place.weather, place.temperature, place.light, place.terrain, place.hazards)):
            judgement.surroundings = "none"
        foe, target = None, None
        name = " ".join(judgement.target.split())
        if name and (judgement.attack or judgement.enemy_attacks) and name.casefold() != story["player"]["name"].casefold():
            key = meet(world, name)
            person = world.characters[key] if key else Person(name=name)
            known_text = plain(f"{recent} {text}").split()
            if not key and (not values["world.cards"] or not any(w in known_text for w in plain(name).split() if len(w) > 2)):
                key, person = None, None
            elif not person.alive:
                key, person = None, None
            else:
                target = {"id": key or new_id(), "name": person.name, "threat": person.threat or judgement.threat}
                # Worked out on a copy: only apply_roll changes the world, so a retry gives the same result.
                foe = world.give_stats(person.model_copy(deep=True), judgement.threat)
        roll = rules.roll(sheet, judgement, first_round=world.fight_round == 0, foe=foe)
        if target:
            roll["against"] = target
            if (roll["in_fight"] or judgement.attack) and not person.companion:  # they don't join in against one of their own
                await self._party_round(story, world, values, text, roll, foe, minds)
        return roll, ""

    async def _party_round(self, story: dict, world: World, values: Values, text: str, roll: dict, foe, minds: dict | None = None) -> None:
        """What the party does in this round under the simple rules, written into `roll`. The world stays as it is."""
        rules, foe, d = self.rules[world.rules_mode], foe.model_copy(deep=True), self.rules[world.rules_mode].dice.randint
        against, name = roll["against"], story["player"]["name"]
        foe.hp = max(0, foe.hp - roll.get("dealt", 0))
        there = {k: (p, world.give_stats(p.model_copy(deep=True), p.threat)) for k, p in party.members(world, here=True).items()}
        if not there or not foe.hp:
            return
        sheet = world.current_sheet
        scene = party.Scene(
            members=[party.Fighter(id=k, name=p.name, share=s.hp / s.max_hp, options=SIMPLE_MOVES) for k, (p, s) in there.items() if s.hp],
            allies=[party.Fighter(id="player", name=name, share=sheet.hp / sheet.max_hp), *(party.Fighter(id=k, name=p.name, share=s.hp / s.max_hp) for k, (p, s) in there.items())],
            foes=[party.Fighter(id=against["id"], name=against["name"], share=foe.hp / foe.max_hp)])
        picks, orders = await party.choose(self.roles, story, world, scene, text, values["party.control"], against["id"], minds)
        lines, guards, back = [], {}, set()
        for key, pick in picks.items():
            person, stats = there[key]
            line = {"id": key, "name": person.name, "act": pick.act, "text": f"{person.name} keeps up their guard"}
            if pick.act == "fall_back":
                back.add(key)
                line["text"] = f"{person.name} falls back out of reach"
            elif pick.act == "protect":
                guards[pick.target] = key
                line["text"] = f"{person.name} stands in front of {name if pick.target == 'player' else there[pick.target][0].name}"
            elif pick.act == "attack" and foe.hp:
                die = d(1, 20)
                hit = die == 20 or die > 1 and die + stats.attack >= foe.defence
                dealt = min(foe.hp, max(1, d(1, 6 if person.threat in ("", "ordinary") else 8) + stats.level // 2)) if hit else 0
                foe.hp -= dealt
                line |= {"die": die, "total": die + stats.attack, "target": foe.defence, "dealt": dealt,
                         "text": f"{person.name} {'hits' if hit else 'misses'} {against['name']}" + (f" for {dealt}" if hit else "") + (f"; {against['name']} goes down" if hit and not foe.hp else "")}
            elif pick.act == "attack":
                line["text"] = f"{person.name} stands ready"
            if pick.refuses:
                line["text"] = f"{person.name} refuses to do as told: {pick.refuses}. {line['text']}"
            lines.append(line)

        def hurt(key: str, amount: int, how: str) -> None:
            stats = there[key][1]
            lost = min(stats.hp, amount)
            stats.hp -= lost
            lines.append({"id": key, "name": there[key][0].name, "hurt": lost, "text": f"{how} for {lost}" + ("; they go down" if not stats.hp else "")})

        if (guard := guards.get("player")) and roll["damage"]:
            hurt(guard, roll["damage"], f"{there[guard][0].name} takes the blow meant for {name}")
            roll["damage"] = 0
        elif foe.hp and not roll["damage"] and not roll.get("enemy_attack") and (open_ := [k for k, (_, s) in there.items() if s.hp and k not in back]):
            key = open_[d(1, len(open_)) - 1]  # with the player unhurt, the enemy turns on someone else
            key = guards.get(key, key)
            die, wary = d(1, 20), 2 if picks.get(key) and picks[key].act == "dodge" else 0
            if die == 20 or die > 1 and die + foe.attack >= there[key][1].defence + wary:
                hurt(key, rules._damage(FOE_HARM[against["threat"]]), f"{against['name']} hits {there[key][0].name}")
            else:
                lines.append({"id": key, "name": there[key][0].name, "text": f"{against['name']} strikes at {there[key][0].name} and misses"})
        roll["party"], roll["orders"] = lines, {k: o.model_dump() for k, o in orders.items()}

    async def _decide_built(self, story: dict, world: World, values: Values, kind: str, text: str, uses: list[dict] | None, minds: dict | None = None) -> tuple[dict | None, str]:
        roll, note = await self._plan_built(story, world, values, kind, text, uses)
        if roll and party.members(world, here=True) and roll["plan"].get("ends") != "always" and (world.fight or roll["plan"]["foes"]):
            plan = roll["plan"]
            members, allies, foes = engine(world).scene(world, story["player"]["name"], plan["foes"])
            focus = next((t for u in plan["uses"] for t in u.get("targets", []) if t in {f["id"] for f in foes}), "")
            picks, orders = await party.choose(self.roles, story, world, party.Scene(members=members, allies=allies, foes=foes), text, values["party.control"], focus, minds)
            plan["party"] = {k: p.model_dump() for k, p in picks.items()}
            plan["orders"] = {k: o.model_dump() for k, o in orders.items()}
        return roll, note

    async def _plan_built(self, story: dict, world: World, values: Values, kind: str, text: str, uses: list[dict] | None) -> tuple[dict | None, str]:
        """For a character built by the rules: a plan for the whole round, played by apply_roll."""
        name = story["player"]["name"]
        fighting = bool(world.fight)
        shown = referee.view(world, name)
        recent = "\n".join(t["text"] for t in story["turns"][-3:-1])[-2500:]
        behind = "\n".join(as_read(m.matter, m.truth) for m in settled(world)[:4]) if in_use(world) else ""  # they may name somebody the story only calls a guard
        turn = lambda plan: {"kind": "turn", "plan": referee.arm(world, plan, behind + "\n" + "\n".join(t["text"] for t in story["turns"][-7:] if t["kind"] in ("narrator", "opening")))}  # noqa: E731
        if world.current_sheet.hp == 0:
            return turn({"uses": [], "foes": []}), ""
        hint = next((referee.skill_name(shown, str(u.get("skill", ""))) for u in uses or [] if u.get("id") == "hint"), "")
        uses = [u for u in uses or [] if u.get("id") != "hint"]
        plan = referee.clicked(world, name, shown, uses) if uses else None
        plan = plan if plan and plan["uses"] else None
        if plan and not referee.needs_enemy(world, shown, plan["uses"]):
            return turn(plan), ""
        if values["rules.rolls"] == "off" and not plan:
            return None, ""
        try:
            ruling = await self.roles.ask(
                story["id"],
                referee.JUDGE.format(game=engine(world).NAME, frequency=FREQUENCY[values["rules.rolls"]], skills=", ".join(s["name"] + (f" ({s['hint']})" if s.get("hint") else "") for s in shown["skills"]), actions=referee.listing(shown)) + (restrictions.NO_ROLL if bonds.on(world) else ""),
                f"State:\n{story_brief(story, world, values['world.card_budget'], limits(values), min(700, values['world.lore_budget'])).text}\n\nStory so far:\n{recent}\n\n"
                f"The player {'says' if kind == 'say' else 'does'}: {text}"
                + ("\nThis is meant for the enemies in the scene, and the player hasn't named them. List them in enemies." if plan else "")
                + (f"\nThe player wants to use {hint} if this takes a roll." if hint else ""),
                referee.Ruling, 500,
            )
        except LLMError as exc:
            log.warning("Judging failed: %s", exc)
            if fighting or plan:
                return turn(plan or {"uses": [], "foes": []}), "The helper model couldn't judge this action, so only what was picked counts."
            return None, "The helper model couldn't judge this action, so nothing was rolled."
        made = referee.planned(world, name, shown, ruling, plain(f"{recent} {text} {behind}"), cards=values["world.cards"], said=text, only_talk=only_talk(kind, text))
        if not hint and asks(kind, text):  # nobody fails to ask
            made["uses"] = [u for u in made["uses"] if u["id"] != "check" or u["skill"].casefold() in INFLUENCE]
        for use in made["uses"]:
            if hint and use["id"] == "check":
                use["skill"] = hint
        if plan:  # the player already picked what to use; only the enemies were missing
            for use in plan["uses"]:
                use["targets"] = use.get("targets") or next((u["targets"] for u in made["uses"] if u["id"] == use["id"]), [])
            made["uses"] = plan["uses"]
        if made["uses"] or made["foes"] or made.get("finish") or fighting:
            return turn(made), ""
        return None, ""

    def _play_built(self, world: World, roll: dict, values: Values, name: str) -> list[dict]:
        changes = [change(f"New character: {n}", character=key) for key, n in referee.bring_in(world, roll["plan"])]
        self._take_orders(world, roll["plan"].get("orders"))
        referee.hand_out(world, roll["plan"])
        fought = bool(world.fight or roll["plan"]["foes"])
        changes += engine(world).play(world, name, roll, values["rules.difficulty"] == "relaxed", self.dice)
        roll.pop("defeat", None)
        world.follow_rules_mode()
        if fought and not world.fight:
            party.tidy_orders(world)
        if engine(world).dead(world.current_sheet):
            self._defeat(world, roll, values)
            world.fight = {}
            engine(world).spare(world.current_sheet)
            roll["hp"] = world.current_sheet.hp
        return changes

    @staticmethod
    def _take_orders(world: World, orders: dict | None) -> None:
        for key, order in (orders or {}).items():
            if key in world.characters:
                world.characters[key].order = party.Order(**order)

    def apply_roll(self, world: World, roll: dict, values: Values, name: str = "") -> list[dict]:
        """Carry out a settled roll and list what it changed. The same roll always does the same, as Retry needs."""
        if roll["kind"] == "turn":
            changes = self._play_built(world, roll, values, name)
            if not world.fight:
                self._come_round(world, changes)
            return changes
        sheet = world.current_sheet
        self._take_orders(world, roll.get("orders"))
        changes = self._strike(world, roll)
        fought = bool(world.fight_round or roll["in_fight"] or roll.get("against"))
        world.fight_round = world.fight_round + 1 if roll["in_fight"] else 0
        against = roll.get("against")
        if not world.fight_round or (against and not against.get("hp")):
            world.foe = ""
            self._come_round(world, changes)
            if fought:
                party.tidy_orders(world)
        elif against and not world.characters[against["id"]].companion:
            world.foe = against["id"]
        roll.pop("defeat", None)
        if roll["kind"] in ("party", "finish"):
            if roll["kind"] == "finish":
                world.characters[roll["against"]["id"]].alive = False
        elif roll["kind"] == "death save":
            if roll["die"] == 20:
                sheet.hp = 1
            elif roll["die"] >= 10:
                sheet.death_successes = min(3, sheet.death_successes + 1)
            else:
                sheet.death_failures = min(3, sheet.death_failures + (2 if roll["die"] == 1 else 1))
            if sheet.death_successes == 3:
                sheet.hp = 1
            if sheet.death_failures == 3:
                self._defeat(world, roll, values)
            if sheet.hp:
                sheet.death_successes = sheet.death_failures = 0
        else:
            damage = roll["damage"]
            if values["rules.difficulty"] == "relaxed" and damage:
                damage = max(1, damage // 2)
            roll["damage_taken"] = min(damage, sheet.hp)
            sheet.hp -= roll["damage_taken"]
            if roll["damage_taken"]:
                changes.append(change(f"You took {roll['damage_taken']} damage", character="player"))
            if damage and sheet.hp == 0 and not self.rules[world.rules_mode].dying:
                self._defeat(world, roll, values)
                changes += self.fight_over(world)
        roll["hp"], roll["max_hp"] = sheet.hp, sheet.max_hp
        return changes

    @staticmethod
    def _strike(world: World, roll: dict) -> list[dict]:
        """The other side of a fight: whoever the player attacked, or who attacked them."""
        if not (against := roll.get("against")):
            return []
        changes = []
        if against["id"] not in world.characters and world._atlas and against["id"] in world._atlas.cards:
            world._atlas.bring(world, against["id"])  # a retry of the turn in which they appeared
            changes.append(change(f"New character: {against['name']}", character=against["id"]))
        elif against["id"] not in world.characters:
            world.characters[against["id"]] = Person(name=against["name"], here=True, location=world.location, card="pending")
            changes.append(change(f"New character: {against['name']}", character=against["id"]))
        person = world.characters[against["id"]]
        person.here, person.location = True, world.location
        stats = world.give_stats(person, against["threat"])
        if dealt := min(roll.get("dealt", 0) + sum(p.get("dealt", 0) for p in roll.get("party", [])), stats.hp):
            stats.hp -= dealt
            left = "and went down" if stats.hp == 0 else f"{stats.hp} of {stats.max_hp} hit points left"
            changes.append(change(f"{person.name} took {dealt} damage, {left}", character=against["id"]))
        for line in roll.get("party", []):
            if line.get("hurt") and (member := world.characters.get(line["id"])):
                own = world.give_stats(member, member.threat)
                own.hp = max(0, own.hp - line["hurt"])
                changes.append(change(f"{member.name} took {line['hurt']} damage, {f'{own.hp} of {own.max_hp} hit points left' if own.hp else 'and went down'}", character=line["id"]))
        world.follow_rules_mode()
        against["hp"], against["max_hp"] = stats.hp, stats.max_hp
        return changes

    def fight_over(self, world: World) -> list[dict]:
        """A fight that ended by words or by the player's fall."""
        changes: list[dict] = []
        world.foe = ""
        self._come_round(world, changes)
        party.tidy_orders(world)
        return changes

    @staticmethod
    def _come_round(world: World, changes: list[dict]) -> None:
        """Party members who went down survive the fight."""
        for key, person in party.members(world, here=True).items():
            if (stats := world.stats_of(person)) and stats.hp == 0:
                stats.hp = 1
                changes.append(change(f"{person.name} comes round, badly hurt", character=key))
        world.follow_rules_mode()

    @staticmethod
    def _defeat(world: World, roll: dict, values: Values) -> None:
        sheet = world.current_sheet
        roll["defeat"] = values["rules.difficulty"]
        world.fight_round = 0
        if roll["defeat"] == "deadly":
            world.dead = True
            return
        sheet.hp = max(1, sheet.max_hp // 2) if roll["defeat"] == "relaxed" else 1
        if roll["defeat"] == "normal":
            world.money //= 2

    async def record(self, story: dict, world: World, passage: str, player_text: str, values: Values, hurt: bool, struck: tuple[str, ...] = (), roll: dict | None = None, told: str = "", asked: bool = False, minds: dict | None = None, entry: int = 0) -> dict:
        """`told` is what the player wrote as story, which is true as it stands. `entry` is the id of the turn.

        Ask what the passage changed, check it, apply it to `world`. Returns what to save with the turn."""
        name, bonded = story["player"]["name"], bonds.on(world)
        form = (LivingBondUpdate if bonded else LivingUpdate) if world._atlas else (BondUpdate if bonded else WorldUpdate)
        if daily := bonds.everyday(world):
            form = create_model(f"{form.__name__}Day", __base__=(bonds.ReportedDay, form))
        told_only, mortal = world.rules_mode == "none", False
        if told_only:
            party.tidy_orders(world)
            if mortal := values["rules.difficulty"] == "deadly" and not world.dead:
                form = create_model(f"{form.__name__}Fate", __base__=(Fate, form))
        known = in_play(world, f"{player_text}\n{passage}") if values["memory.facts"] else None
        if known is not None:
            learns = values["memory.knowers"] and known
            form = create_model(f"{form.__name__}Facts", __base__=(*([facts.Learning] if learns else []), *([facts.Unshared] if values["memory.knowers"] else []), facts.Lasting, form))
        if values["voices.engine"] == "natural" and values["voices.emotion"]:
            form = create_model(f"{form.__name__}Heard", __base__=form, speakers=(list[Heard], Field([], description="One entry for each numbered quote")))
        unlucky = chance.told_of_failure(roll, passage)
        opening = "" if any(t["kind"] == "narrator" and t.get("id") != entry for t in story["turns"]) else story.get("opening") or ""  # for the first reply only
        began = opening[-2500:] if known is not None and values["memory.knowers"] and not any(f.kind == "private" for f in world.facts.values()) else ""  # on record already, from before the first reply
        record = brief(world, name, player_text, passage, values["world.card_budget"], limits(values), min(1200, values["world.lore_budget"])).text
        try:
            update = await self.roles.ask(
                story["id"], (UPDATER.replace(WOUNDS_COUNTED, WOUNDS_TOLD) if told_only else UPDATER) + (LIVING if world._atlas else "") + (bonds.REPORT if bonded else "") + (bonds.REPORT_DAY if daily else "") + (facts.REPORT + (facts.REPORT_PRIVATE if values["memory.knowers"] else "") + (facts.REPORT_TOLD if learns else "") if known is not None else ""),
                f"The player's character is {name}.\n\nOn record:\n{record}\n"
                + clothes_now(world, name) + looks_now(world, name, record) +
                f"Known places: {', '.join(p.name for p in world.locations.values()) or 'none'}\n"
                f"Conditions: {', '.join(world.current_sheet.conditions) or 'none'}\n\n"
                + (f"{facts.BEGAN}{began}\n\n" if began else "")
                + (f"Facts on record:\n{facts.listed([world.facts[k] for k in known])}\n\n" if known is not None else "")
                + (f"What the player told as story. It happened just before the newest passage and counts exactly like it, so report what it changed too, and who dealt with the player's character in it:\n{told}\n\n" if told
                   else f"The player's action: {player_text}\n\n" if player_text else "")
                + (f"This part only tells how a roll of the player failed. It was bad luck or poor skill, so nothing lasting is learned from it: {unlucky[:500]}\n\n" if unlucky else "")
                + (f"Newest passage:\n{passage}" if passage else "There is no newer passage.")
                + (f"\n\nQuotes in it:\n{listed}" if (listed := numbered(passage)) else ""),
                form, (3000 if bonded else 2500) + (400 if known is not None else 0),
            )
        except LLMError as exc:
            log.warning("World update failed: %s", exc)
            return {"note": "The helper model couldn't record what changed, so the world stays as it was."}
        if update.quests:
            await offers.check_answers(self.roles, story, world, update.quests, player_text, passage)
        went = await whereabouts.check(self.roles, story["id"], world, update, player_text, passage, told, opening)
        if known is not None and values["memory.knowers"]:
            update.private = update.private or await unshared.check(self.roles, story["id"], world, name, update, player_text, passage, began)
        settled = roll if roll and roll["kind"] == "turn" else None
        if settled:
            referee.leave_settled(update, settled, world)
        before = set(world.characters)
        changes, refused = apply_update(world, update, f"{player_text}\n{passage}", name, hurt, struck, values["world.cards"], limits(values), told, asked, minds, roll, known, entry, unlucky, went=went, began=began)
        if world.fight:
            referee.recognise(world, before, f"{told}\n{passage}")
        if mortal and update.player_died and DEATH.search(passage):
            world.dead = True
            changes.append(change(f"{name} died", character="player"))
        if daily:
            bonds.happen(world, self.dice or random.SystemRandom())
        if built(world):
            changes += [change(f"{name} has run out", character="player") for name in engine(world).after_story(world)]
        said = speakers(update.speakers, passage, lambda who: "player" if plain(who) in (plain(name), *plain(name).split()[:1], "you", "player") else find_person(world, who))
        felt = moods(update.speakers, passage)
        return {"changes": changes, "refused": refused, **({"speakers": said} if said else {}), **({"moods": felt} if felt else {})}


class SheetIdea(BaseModel):
    """The model ranks; code turns ranks into fair numbers."""

    class_name: str = Field("Adventurer", description="A short class or profession")
    abilities_best_first: list[str] = Field([], description="All six ability names, best first")
    skills_best_first: list[str] = Field([], description="The four skills this character is best at, best first")
    weakest_skill: str = ""


class WordsIdea(BaseModel):
    """The same for a story without a game system."""

    good_at: str = Field("", description="What this character is good at: skills, knowledge, powers and strengths, separated by commas, at most 25 words")
    bad_at: str = Field("", description="What they are bad at: weaknesses and things they never learned, separated by commas, at most 15 words")


async def suggest_sheet(roles: Roles, rules: Rules, story: dict):
    player, world = dict(story["player"]), world_of(story)
    words = world.sheet.none
    if rules.mode == "none":
        idea = await roles.ask(
            story["id"], "You help set up the main character of an interactive story. Judge only from the description, and write in English.",
            f"World: {setting(story)}\nCharacter: {player['name']}. {player['description']}", WordsIdea, 300)
        return words.model_copy(update={"good_at": " ".join(idea.good_at.split())[:400], "bad_at": " ".join(idea.bad_at.split())[:400]})
    if world.rules_mode == "none":  # the numbers are made from the card, for someone in the state they are in now
        details = world.player
        player["description"] = " ".join(x for x in (player["description"], details.personality, words.good_at and f"Good at: {words.good_at}.", words.bad_at and f"Bad at: {words.bad_at}.") if x)
        sheet, left = bring_back(await _suggest_numbers(roles, rules, {**story, "player": player}), words.conditions)
        sheet.conditions = left
        return sheet
    return await _suggest_numbers(roles, rules, story)


async def _suggest_numbers(roles: Roles, rules: Rules, story: dict):
    player = story["player"]
    names = SKILL_NAMES[rules.mode]
    idea = await roles.ask(
        story["id"],
        "You help set up a role-playing character. Judge only from the description. "
        f"Ability names: {', '.join(ABILITIES)}. Skill names: {', '.join(names)}.",
        f"World: {setting(story)}\nCharacter: {player['name']}. {player['description']}", SheetIdea, 400,
    )
    lookup = {n.casefold(): n for n in names}
    skills = list(dict.fromkeys(lookup[s.casefold()] for s in idea.skills_best_first if s.casefold() in lookup))[:4]
    if rules.mode == "simple_d20":
        values = dict.fromkeys(SIMPLE_SKILLS, 0) | dict(zip(skills, (3, 2, 2, 1)))
        weak = lookup.get(idea.weakest_skill.casefold())
        if weak and weak not in skills:
            values[weak] = -1
        return SimpleSheet(skills=values)
    order = [a for a in dict.fromkeys(x.casefold() for x in idea.abilities_best_first) if a in ABILITIES]
    order += [a for a in ABILITIES if a not in order]
    if rules.mode == "opend6":
        made = D6Sheet(class_name=idea.class_name.strip()[:40] or "Adventurer", skills=dict(zip([*skills, *(s for s in ("dodge", "firearms", "search", "persuasion") if s not in skills)], (6, 6, 5, 4))))
        for a, n in zip(dict.fromkeys(D6_SKILLS[s] for s in made.skills), (3, 2, 1)):
            made.attributes[a] += n
        for a in sorted(D6_FOR, key=lambda a: made.attributes[a])[: sum(made.attributes.values()) - 54]:
            made.attributes[a] -= 1
        while sum(made.attributes.values()) > 54:
            made.attributes[max((a for a in D6_FOR if made.attributes[a] <= 9), key=lambda a: made.attributes[a])] -= 1
        return made
    if rules.mode == "cwn":
        made = CwnSheet(class_name=idea.class_name.strip()[:40] or "Operator", abilities={a: dict(zip(order, (14, 12, 11, 10, 9, 7)))[a] for a in ABILITIES}, skills=dict(zip([s.casefold() for s in skills], (1, 1, 0, 0))))
        made.hp = made.max_hp = 6 + made.modifier("constitution")
        return made
    if rules.mode == "pf2e":
        modifiers = dict(zip(order, (4, 3, 2, 1, 0, 0)))
        hp = 16 + modifiers["constitution"]
        return PfSheet(class_name=idea.class_name.strip()[:40] or "Adventurer", abilities={a: modifiers[a] for a in ABILITIES}, skills=skills, hp=hp, max_hp=hp, armor_class=14 + modifiers["dexterity"])
    abilities = dict(zip(order, (15, 14, 13, 12, 10, 8)))
    hp = 8 + (abilities["constitution"] - 10) // 2
    return FiveSheet(
        class_name=idea.class_name.strip()[:40] or "Adventurer", abilities={a: abilities[a] for a in ABILITIES},
        skills=skills, saves=order[:2], hp=hp, max_hp=hp, armor_class=12 + (abilities["dexterity"] - 10) // 2,
    )


DEFEAT = {
    "relaxed": "The player is beaten but comes round safely nearby.",
    "normal": "The player is beaten and survives, but it costs them: half their money is gone, and they are captured, robbed or left behind.",
    "deadly": "The player's character dies. Tell the death and end there.",
}


BAD_LUCK = "What failed is bad luck or poor skill. Nobody and nothing caused it, and nobody takes it for a sign."
NOT_LOST = ("Failing costs time, attention, position or trust. It never destroys or hides for good what the story needs: "
            "the player's character learns part of it, or another way to it shows.")


def tell(roll: dict, name: str = "The player") -> str:
    """The settled result, as the narrator hears it."""
    if roll["kind"] == "finish":
        return f"[Already decided: {roll['against']['name']} is helpless and the player's character kills them. Tell exactly this as story, and how those present take it. Nobody else is wounded or killed.]"
    if roll["kind"] == "turn":
        lost = "failure" in roll.get("outcome", "") and any(u.get("id") == "check" for u in roll["plan"].get("uses", [])) and not roll["plan"].get("foes") and not roll.get("standing")
        parts = [referee.tell(roll, name), BAD_LUCK if chance.failed(roll) else "", NOT_LOST if lost else "", DEFEAT.get(roll.get("defeat", ""), "")]
        return (
            "[Already decided by the dice. " + " ".join(p for p in parts if p) + " Tell exactly this as story, with everyone's part in it. "
            "Nobody else acts, is wounded or is killed. What someone couldn't do doesn't happen. Don't mention dice, numbers or rules terms.]"
        )
    parts = [f"{roll['skill']}: {roll['outcome'].upper()}."] if roll["kind"] != "party" else ["The player's character makes no attack of their own."]
    if first := roll.get("initiative"):
        parts.append("The player acts first." if first["first"] == "player" else "The enemy acts first.")
    if attack := roll.get("enemy_attack"):
        parts.append("The enemy's attack hits." if attack["hit"] else "The enemy's attack misses.")
    if roll.get("attack") and (foe := roll.get("against")):
        if not roll.get("dealt"):
            parts.append(f"The player's attack doesn't wound {foe['name']}.")
        elif any(p.get("dealt") for p in roll.get("party", [])):
            parts.append(f"The attack wounds {foe['name']}.")
        elif foe["hp"] == 0:
            parts.append(f"The attack takes {foe['name']} out of the fight: dead or out cold, as fits the blow.")
        else:
            state = "badly wounded" if foe["hp"] <= foe["max_hp"] * 0.4 else "wounded"
            parts.append(f"The attack wounds {foe['name']}, who is now {state} but still standing.")
    if mates := roll.get("party"):
        parts.append("The player's party, in this order: " + "; ".join(re.sub(r" for \d+", "", p["text"]) for p in mates) + ".")
        if foe := roll.get("against"):
            parts.append(f"{foe['name']} is out of the fight: dead or out cold, as fits the blow." if not foe["hp"] else f"{foe['name']} is still standing.")
    if roll.get("damage_taken"):
        parts.append(f"The player is hurt ({roll['damage_taken']} damage, {roll['hp']} of {roll['max_hp']} hit points left).")
    elif roll["kind"] in ("check", "party"):
        parts.append("The player takes no injury.")
    if roll["kind"] == "death save":
        parts.append("The player is unconscious and fighting for life." if roll["hp"] == 0 else "The player comes to.")
    elif roll["hp"] == 0 and not roll.get("defeat"):
        parts.append("The player falls unconscious.")
    if roll["kind"] == "check" and "failure" in roll["outcome"] and not roll.get("in_fight"):
        parts.append(NOT_LOST)
    parts.append(DEFEAT.get(roll.get("defeat", ""), ""))
    return (
        "[Already decided by the dice. " + " ".join(p for p in parts if p) + " Tell exactly this result as story. "
        "Nobody else is wounded or killed. \"Success at a cost\" means it works but something goes wrong. Don't mention dice or numbers, and don't add "
        "other injuries to the player, or items or money the result doesn't imply.]"
    )
