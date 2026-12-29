"""One round at the table under the Pathfinder rules. Code decides everything here.

There is no map. Everyone in the fight can reach everyone else; distances and moving about are told to the narrator.
"""
import re

from .. import blows
from ..five.dice import Tape
from .bodies import HELPLESS, PHYSICAL, VALUED, Body, Creature, Hero, Weapon, by_level, known, together
from .build import slug
from .values import number, show

OUTCOMES = ("critical failure", "failure", "success", "critical success")
KEYS = dict(zip(OUTCOMES, ("cf", "f", "s", "cs")))
LEVEL_DC = (13, 14, 15, 16, 18, 19, 20, 22, 23, 24, 26, 27, 28, 30, 31, 32, 34, 35, 36, 38, 39, 40, 42, 44, 46, 48, 50)  # from level -1
XP_BY_DIFFERENCE = {-4: 10, -3: 15, -2: 20, -1: 30, 0: 40, 1: 60, 2: 80, 3: 120, 4: 160}
LIVING = {"undead", "construct"}
STEADY = 15  # flat check against lasting damage

# What a skill used against someone does: (skill, against, what follows by outcome). Effects are (who, condition, value, rounds); rounds 0: this turn, -1: until it is ended.
MANEUVERS = {
    "demoralize": ("intimidation", "will", {"cs": [("them", "frightened", 2, None)], "s": [("them", "frightened", 1, None)]}),
    "trip": ("athletics", "reflex", {"cs": [("them", "prone", 1, None)], "s": [("them", "prone", 1, None)], "cf": [("me", "prone", 1, None)]}),
    "grapple": ("athletics", "fortitude", {"cs": [("them", "restrained", 1, 1)], "s": [("them", "grabbed", 1, 1)], "cf": [("me", "grabbed", 1, 1)]}),
    "shove": ("athletics", "fortitude", {"cf": [("me", "prone", 1, None)]}),
    "reposition": ("athletics", "fortitude", {"cf": [("me", "prone", 1, None)]}),
    "disarm": ("athletics", "reflex", {"cs": [("them", "disarmed", 1, None)], "s": [("them", "shaken-grip", 1, 1)], "cf": [("me", "off-guard", 1, 1)]}),
    "feint": ("deception", "perception", {"cs": [("them", "exposed", 1, 1)], "s": [("them", "exposed", 1, 0)], "cf": [("me", "off-guard", 1, 1)]}),
    "bon-mot": ("diplomacy", "will", {"cs": [("them", "stung", 3, 10)], "s": [("them", "stung", 2, 10)]}),
    "tumble-through": ("acrobatics", "reflex", {}),
}
ATTACKS = {"trip", "grapple", "shove", "disarm", "reposition"}  # these count for the multiple attack penalty
HOLDS = {"grabbed", "restrained", "immobilized"}


class Cant(Exception):
    """Something the rules don't allow right now."""


def cost_of(text) -> int:
    """Actions something takes. 0: free or a reaction; 9: longer than a turn."""
    text = str(text or "")
    return int(text[0]) if text[:1] in "123" and (len(text) == 1 or " to " in text or " or " in text) else 0 if text in ("free", "reaction", "") else 9


def time_of(spell: dict) -> int | None:
    """How long a spell lasts, in rounds. None: no time given."""
    text = str(spell.get("duration", "")).casefold()
    if m := re.search(r"(\d+)?\s*(round|minute|hour|day)", text):
        return int(m[1] or 1) * {"round": 1, "minute": 10, "hour": 600, "day": 14400}[m[2]]
    return 1 if "next turn" in text else 0 if "end of" in text and "turn" in text else 14400 if "unlimited" in text or "daily" in text else 10 if text.startswith("sustain") else None


class Table:
    def __init__(self, pack, hero: Hero, bodies: list[Body], tape: Tape, *, fighting=False, round_=0, first="party", now=0, dark=False, relaxed=False):
        self.pack, self.hero, self.bodies, self.tape = pack, hero, bodies, tape
        self.fighting, self.round, self.first, self.now, self.dark, self.relaxed = fighting, round_, first, now, dark, relaxed
        self.events: list[dict] = []
        self.sums: list[str] = []
        self.main: dict | None = None
        self.active: Body = hero
        self.left = 3  # actions left in this turn
        self.struck = 0  # attacks this turn, for the multiple attack penalty
        self.reacted: set[str] = set()
        self.held = ""  # why the last damage came to nothing
        self.marks: set[str] = set()  # what happened this turn
        self.engaged: dict[str, set[str]] = {}  # who fights whom at arm's length
        self.taken = self.xp = 0
        self.xp_from: list[str] = []
        self.items: list[dict] = []
        self.spent_items: list[str] = []
        self.faded: list[str] = []
        self.failed = False
        self.dead = False
        self.initiative: dict | None = None
        self.picks: dict[str, dict] = {}

    # --- telling and who is who ---

    def say(self, text: str, who: Body | None = None, roll: dict | None = None, **more) -> None:
        more |= blows.weight(self, more)
        if self.sums:  # how it was reckoned: for the player's questions, never for the narrator
            more["sums"], self.sums = " ".join(self.sums), []
        self.events.append({k: v for k, v in {"text": text, "who": who.id if who else "", "side": who.side if who else "", "roll": roll, **more}.items() if v not in ("", None)})

    def alive(self, side: str) -> list[Body]:
        return [b for b in self.bodies if b.side == side and b.hp > 0]

    @property
    def foes(self) -> list[Body]:
        return self.alive("foes")

    @property
    def party(self) -> list[Body]:
        return [b for b in self.bodies if b.side == "party" and (b.hp > 0 or b.is_hero)]

    def others(self, body: Body) -> list[Body]:
        return self.alive("foes" if body.side == "party" else "party")

    def body(self, id_: str) -> Body | None:
        return next((b for b in self.bodies if b.id == id_), None)

    # --- dice ---

    def sum(self, formula, look=lambda p: 0) -> int:
        got = number(formula, look, lambda n, sides: sum(self.tape.d(sides) for _ in range(n)))
        return int(got) if isinstance(got, (int, float)) else 0

    def check(self, body: Body, label: str, parts: list[dict], dc: int, *, selectors=frozenset(), facts=frozenset(), edge="none", main=True, rescue=True) -> dict:
        """A d20 against a difficulty, with the four outcomes. Ten more or less, or a natural 20 or 1, moves it a step."""
        facts = set(facts)
        if e := next((e for e in body.effects if e.get("next") and (not e.get("next_on") or set(e["next_on"]) & selectors)), None):  # such as Guidance or Sure Strike
            parts = together([*parts, {"name": e["name"], "type": e.get("type", "status"), "value": e.get("value", 0)}])
            edge = "advantage" if e.get("twice") and edge != "disadvantage" else edge
            body.effects.remove(e)
        total = sum(p["value"] for p in parts)

        def throw():
            dice = [self.tape.d(20)]
            if edge in ("advantage", "disadvantage"):
                dice.append(self.tape.d(20))
            die = (min if edge == "disadvantage" else max)(dice)
            at = 3 if die + total >= dc + 10 else 2 if die + total >= dc else 1 if die + total > dc - 10 else 0
            at = min(3, at + 1) if die == 20 else max(0, at - 1) if die == 1 else at
            return dice, die, body.better(set(selectors), OUTCOMES[at], facts | {f"check:total:natural:{die}"})

        dice, die, outcome = throw()
        helped = []
        if rescue and body.is_hero and outcome == "critical failure" and body.sheet.hero_points and "hero-points" not in body.sheet.auto_off and body.hp > 0 and edge == "none" and (self.fighting or main):
            body.sheet.hero_points -= 1
            again = throw()
            helped = ["a hero point"]
            dice, die, outcome = [*dice, *again[0]], again[1], again[2]
        roll = {"skill": label, "dice": dice, "die": die, "edge": edge, "bonuses": [{"name": p["name"], "value": p["value"]} for p in parts if p["name"]], "total": die + total, "target": dc, "outcome": outcome,
                "ok": outcome in OUTCOMES[2:], "crit": outcome == "critical success", **({"helped": helped} if helped else {})}
        if main and body is self.hero and self.main is None:
            self.main = roll
        return roll

    def flat_check(self, dc: int) -> tuple[int, bool]:
        die = self.tape.d(20)
        return die, die >= dc

    def save(self, body: Body, stat: str, dc: int, by: Body | None, facts=frozenset()) -> dict:
        facts = set(facts) | ({f"origin:trait:{t}" for t in by.traits} if by else set())
        parts = body.stat(stat, facts)
        if body.immune_text(facts) if isinstance(body, Creature) else False:
            return {"skill": stat.capitalize(), "outcome": "critical success", "ok": True, "crit": True, "immune": True}
        return self.check(body, f"{stat.capitalize()} save", parts, dc, selectors={stat, "saving-throw"}, facts=facts, main=False)

    # --- conditions and effects ---

    def add(self, target: Body, e: dict, by: Body | None = None, rounds: int | None = None, *, ends="end") -> dict:
        """`rounds`: how many more turns of `by` it lasts. 0: until the end of the turn that is going on. None: no fixed time."""
        by = by or target
        e = {"by": by.id, **e}
        if rounds is not None:
            if rounds >= 100:
                e["until"] = self.now + rounds // 10
            elif not self.fighting:
                e["until"] = self.now + max(10, rounds // 10)
            else:
                e["rounds"] = rounds + (1 if ends == "end" and self.active is by else 0)
                e["ends"] = ends
        target.effects[:] = [x for x in target.effects if x["id"] != e["id"] or x.get("by") != e["by"] and e.get("each")]
        target.effects.append(e)
        return e

    def afflict(self, target: Body, name: str, value: int, by: Body | None, rounds: int | None = None, quiet=False) -> str:
        """Gives a condition. Returns the words for it, or nothing if it doesn't take."""
        if name == "exposed":
            self.add(target, {"id": "exposed", "name": "Off balance", "to": by.id if by else ""}, by, rounds)
            return "caught off balance"
        if name == "stung":
            self.add(target, {"id": "stung", "name": "Stung by words", "mods": [{"on": ["will", "perception"], "value": -value, "type": "status"}]}, by, rounds)
            return "stung by the words"
        if name in ("disarmed", "shaken-grip"):
            self.add(target, {"id": name, "name": "Disarmed" if name == "disarmed" else "Loose grip", "mods": [{"on": ["strike-attack-roll"], "value": -4 if name == "disarmed" else -2, "type": "circumstance"}]}, by, rounds)
            return "disarmed" if name == "disarmed" else "left with a loose grip"
        if isinstance(target, Creature) and target.immune & {name, *({"emotion", "fear-effects", "fear"} if name in ("frightened", "fleeing") else ()), *({"sleep"} if name == "unconscious" else ()), *({"mental"} if name in ("frightened", "confused", "stupefied", "fascinated", "fleeing") else ())}:
            return ""
        if name in ("dying", "wounded", "doomed") and not target.is_hero:
            return ""
        old = target.effect(f"cond:{name}")
        if old and (old["cond"].get(name, 0) > value or old["cond"].get(name) == value and rounds is None):
            return ""
        shown = f"{name} {value}" if name in VALUED else name
        self.add(target, {"id": f"cond:{name}", "name": shown.capitalize(), "cond": {name: value}}, by, rounds if name != "frightened" or value == 1 else None)
        if name == "drained" and target.is_hero:
            target.hp = max(1, min(target.hp, target.max_hp))
        return shown

    def relieve(self, target: Body, name: str, by: int = 99) -> None:
        for e in list(target.effects):
            if name in e.get("cond", {}):
                left = e["cond"][name] - by
                if left <= 0:
                    target.effects.remove(e)
                else:
                    e["cond"][name], e["name"] = left, f"{name} {left}".capitalize()

    def tick(self, body: Body, when: str) -> None:
        for b in self.bodies:
            for e in list(b.effects):
                if e.get("rounds") is not None and e.get("ends", "end") == when and (e.get("by") == body.id or not self.body(e.get("by", "")) and b is body):
                    e["rounds"] -= 1
                    if e["rounds"] <= 0:
                        b.effects.remove(e)
                        if not e.get("quiet") and b.hp > 0 and e.get("said", True) and not (e.get("cond") and e["rounds"] < 0):
                            self.say(f"{e['name']} ends for {b.name}", b)

    # --- damage ---

    def weigh(self, target: Body, parts: list[list], facts=frozenset()) -> list[list]:
        """What is left of each kind of damage after immunities, weaknesses and resistances. Each counts once."""
        out = []
        immune = target.immune if isinstance(target, Creature) else set()
        for amount, kind, precision in parts:
            if kind in immune or precision and "precision" in immune or kind == "vitality" and not target.traits & {"undead"} or kind == "void" and target.traits & {"undead"} or kind == "bleed" and target.traits & LIVING:
                continue
            out.append([amount, kind, precision])
        sums: dict[str, int] = {}
        for amount, kind, _ in out:
            sums[kind] = sums.get(kind, 0) + amount
        fits = lambda name, kind: name in (kind, "all-damage", "all") or name == "physical" and kind in PHYSICAL or name in ("energy",) and kind in ("fire", "cold", "acid", "electricity", "sonic", "force", "vitality", "void") or name in facts  # noqa: E731
        for kind in sums:
            sums[kind] = max(0, sums[kind] - max([0, *(n for name, n in target.resists("Resistance") if fits(name, kind))]))
        for name, n in target.resists("Weakness"):
            if hit := next((k for k in sums if fits(name, k)), None):
                sums[hit] += n
        return [[n, k, False] for k, n in sums.items() if n > 0]

    def hurt(self, target: Body, parts: list[list], by: Body | None, *, crit=False, facts=frozenset(), blockable=False) -> int:
        """`parts`: [amount, type, precision]. Returns the hit points lost."""
        self.held = f"{target.name} isn't harmed by that"
        rolled = {}
        for n, kind, *_ in parts:
            rolled[kind] = rolled.get(kind, 0) + max(0, n)
        self.sums.append(f"Damage to {target.name}: {' + '.join(f'{n} {k}' for k, n in rolled.items()) or 0}{', doubled by the critical result' if crit else ''}.")
        parts = self.weigh(target, [p for p in parts if p[0] > 0], facts)
        if (total := sum(p[0] for p in parts)):
            self.held = f"{target.name} takes it without harm"
        if total != sum(rolled.values()):
            self.sums.append(f"Immunities, resistances and weaknesses make it {total}.")
        if by and by.side == "foes" and target.side == "party" and not target.is_hero:
            total = self.shielded_by_hero(target, by, total)
        if blockable and total and isinstance(target, Hero):
            before_block = total
            total = self.block(target, total)
            if total != before_block:
                self.sums.append(f"The shield takes {before_block - total}.")
            self.held = f"{target.name}'s shield takes it all" if not total else self.held
        if target.temp and total:
            soaked = min(target.temp, total)
            target.temp -= soaked
            total -= soaked
        if not total:
            return 0
        before = target.hp
        target.hp = max(0, target.hp - total)
        self.sums.append(f"{target.name} has {target.hp} of {target.max_hp} hit points left.")
        if target.is_hero:
            self.taken += min(total, before)
        for e in list(target.effects):  # sleep ends with pain
            if "unconscious" in e.get("cond", {}) and target.hp > 0 and e.get("sleep"):
                target.effects.remove(e)
        if target.hp == 0:
            self.drop(target, by, crit)
        return total

    def drop(self, body: Body, by: Body | None, crit: bool) -> None:
        if body.is_hero:
            if self.relaxed and not body.cond("dying"):
                self.afflict(body, "dying", 1, None)
            else:
                old = body.cond("dying")
                self.die_further(body, (old or body.cond("wounded")) + (2 if crit else 1))
            if not self.dead:
                self.afflict(body, "unconscious", 1, None)
            body.effects[:] = [e for e in body.effects if e["id"] not in ("raised-shield", "rage", "panache")]
            return
        body.effects.clear()
        if by is self.hero:
            self.marks.add("dropped")
        if body.side == "foes" and body.id not in self.xp_from:
            self.xp_from.append(body.id)
            self.xp += self.worth(body)
        for other in self.bodies:  # nobody holds anyone any more
            other.effects[:] = [e for e in other.effects if not (e.get("by") == body.id and set(e.get("cond", {})) & (HOLDS | {"fascinated", "controlled"}))]

    def worth(self, foe: Body) -> int:
        difference = max(-5, min(4, foe.level - self.hero.level))
        return XP_BY_DIFFERENCE.get(difference, 0) if difference > -5 else 5

    def die_further(self, hero: Hero, value: int) -> None:
        limit = 4 - hero.cond("doomed") + (1 if "feat:diehard" in hero.build.facts else 0)
        if value >= limit:
            if hero.sheet.hero_points and "hero-points" not in hero.sheet.auto_off:
                hero.sheet.hero_points = 0
                self.relieve(hero, "dying")
                self.say(f"{hero.name} should be dead, but clings to life (all hero points spent)", hero, down=hero.id)
                self.afflict(hero, "unconscious", 1, None)
                return
            self.dead = True
            hero.sheet.dying = 4
            self.say(f"{hero.name} dies", hero, down=hero.id)
            return
        self.relieve(hero, "dying")
        self.afflict(hero, "dying", value, None)
        self.say(f"{hero.name} is dying ({value} of {limit})", hero, down=hero.id)

    def recovery(self, hero: Hero) -> None:
        dying = hero.cond("dying")
        if not dying:  # stable: wakes when the danger is past
            return self.wake(hero) if not self.fighting else None
        dc = 10 + dying
        die = self.tape.d(20)
        at = 3 if die == 20 or die >= dc + 10 else 2 if die >= dc else 0 if die == 1 or die <= dc - 10 else 1
        roll = {"skill": "Recovery", "dice": [die], "die": die, "edge": "none", "bonuses": [], "total": die, "target": dc, "outcome": OUTCOMES[at], "ok": at > 1, "crit": at == 3}
        self.main = self.main or roll
        left = dying + (-2, -1, 1, 2)[3 - at] if at != 3 else dying - 2
        if at >= 2:
            self.say(f"{hero.name} holds on", hero, roll)
            if left <= 0:
                self.wake(hero)
            else:
                self.relieve(hero, "dying")
                self.afflict(hero, "dying", left, None)
        else:
            self.say(f"{hero.name} slips further away", hero, roll)
            self.die_further(hero, dying + (1 if at == 1 else 2))

    def wake(self, hero: Hero, hp: int = 1) -> None:
        was = hero.cond("dying") or hero.cond("unconscious")
        self.relieve(hero, "dying")
        self.relieve(hero, "unconscious")
        hero.hp = max(hero.hp, hp)
        if was:
            self.afflict(hero, "wounded", hero.cond("wounded") + 1, None)
            self.say(f"{hero.name} comes round", hero)

    def heal(self, target: Body, amount: int, by: Body | None = None) -> int:
        if target.is_hero:
            amount += sum(p["value"] for p in target.flat({"healing-received"}, set()))
        before = target.hp
        if target.is_hero and before == 0 and amount > 0:
            self.wake(target, 0)
        target.hp = min(target.max_hp, target.hp + max(0, amount))
        return target.hp - before

    def gain_temp(self, target: Body, amount: int) -> None:
        target.temp = max(target.temp, amount)

    def lasting(self, target: Body, formula: str, kind: str, by: Body | None) -> None:
        if isinstance(target, Creature) and (kind in target.immune or kind == "bleed" and target.traits & LIVING):
            return
        self.add(target, {"id": f"lasting:{kind}", "name": f"{formula} {'bleeding' if kind == 'bleed' else 'lasting ' + kind + ' damage'}", "lasting": [formula, kind]}, by)

    # --- help from reactions ---

    def ready(self, body: Body) -> bool:
        return body.able and body.id not in self.reacted and self.fighting

    def block(self, hero: Hero, total: int) -> int:
        """Shield Block, with a shield or the Shield cantrip."""
        if "shield-block" in hero.sheet.auto_off or not self.ready(hero):
            return total
        if (e := hero.effect("shield-spell")) and total >= 3:
            hero.effects.remove(e)
            self.reacted.add(hero.id)
            self.say(f"{hero.name}'s magic shield takes part of the blow and breaks", hero)
            return max(0, total - e["hardness"])
        if hero.has("raised-shield") and hero.shield and "feat:shield-block" in hero.build.facts and total >= 3:
            info = hero.shield[1]["shield"]
            over = max(0, total - info["hardness"])
            if over >= hero.shield_left:
                return total  # it would be destroyed
            self.reacted.add(hero.id)
            hero.sheet.used[f"shield:{hero.shield[0]}"] = hero.sheet.used.get(f"shield:{hero.shield[0]}", 0) + over
            self.say(f"{hero.name} catches the blow on the shield", hero)
            return over
        return total

    CHAMPION = {"action:retributive-strike": "strike", "action:glimpse-of-redemption": "weaken", "action:liberating-step": "step"}

    def shielded_by_hero(self, target: Body, by: Body, total: int) -> int:
        hero = self.hero
        how = next((h for a, h in self.CHAMPION.items() if a in hero.build.facts), "")
        if not how or not total or not self.ready(hero) or "champions-reaction" in hero.sheet.auto_off:
            return total
        self.reacted.add(hero.id)
        self.say(f"{hero.name} protects {target.name}", hero)
        if how == "weaken":
            self.afflict(by, "enfeebled", 2, hero, 1)
        if how == "strike" and (w := self.best_weapon(hero, melee=True)):
            self.strike(hero, by, w, step=0, counts=0, reaction=True)
        return max(0, total - 2 - hero.level)

    def opening(self, body: Body, why: str) -> None:
        """Someone shoots or casts within reach of those who punish that."""
        if not self.fighting:
            return
        for b in self.others(body):
            can = isinstance(b, Hero) and "action:reactive-strike" in b.build.facts and "reactive-strike" not in b.sheet.auto_off or isinstance(b, Creature) and any(a["name"] in ("Reactive Strike", "Attack of Opportunity") for a in b.info.get("acts", []))
            if can and self.ready(b) and (w := self.best_weapon(b, melee=True)) and body.hp > 0 and (b.id in self.engaged.get(body.id, set()) or body.id in self.engaged.get(b.id, set())):
                self.reacted.add(b.id)
                self.say(f"{b.name} uses the opening as {body.name} {why}", b)
                self.strike(b, body, w, step=0, counts=0, reaction=True)

    # --- strikes ---

    def best_weapon(self, body: Body, melee: bool | None = None) -> Weapon | None:
        ways = [w for w in body.weapons().values() if melee is None or w.ranged != melee]
        if not ways:
            return None
        worth = lambda w: sum(p["value"] for p in body.to_hit(w, set())) * 1.2 + self.average(body, w)  # noqa: E731
        return max(ways, key=worth)

    def average(self, body: Body, w: Weapon) -> float:
        if w.bonus is not None:
            return sum(number(d[0], lambda p: 0) for d in w.damage) if w.damage else 0
        dice, flat = body.harm(w, set())
        return sum(d["n"] * (d["sides"] + 1) / 2 for d in dice) + sum(p["value"] for p in flat)

    def off_guard(self, by: Body, target: Body, w: Weapon | None) -> bool:
        if target.cond("off-guard") or by.has("hidden") or by.cond("invisible") or any(e["id"] == "exposed" and e.get("to") == by.id for e in target.effects):
            return True
        if w and w.ranged or not self.fighting:
            return False
        if target.is_hero and "feature:deny-advantage" in target.build.facts and by.level <= target.level:
            return False
        near = [b for b in self.alive(by.side) if b is not by and b.able and b.id in self.engaged.get(target.id, set())]
        return bool(near) if by.side == "party" else len(near) > 0 and len([b for b in self.foes if b.able]) > len(self.alive("party"))

    def facts_about(self, by: Body, target: Body, w: Weapon | None = None) -> set[str]:
        out = {f"target:trait:{t}" for t in target.traits} | {f"target:condition:{c}" for c in target.conditions} | {f"target:level:{target.level}", "target:enemy", "target:range-increment:1"}
        out |= {f"target:condition:{c}:{target.cond(c)}" for c in target.conditions & VALUED}
        out |= {f"target:mark:{e['id']}" for e in target.effects if e.get("by") == by.id}
        if self.off_guard(by, target, w):
            out.add("target:condition:off-guard")
        if isinstance(target, Creature) and target.casts:
            out.add("target:caster")
        return out

    def penalty(self, by: Body, w: Weapon | None, step: int, facts: set[str]) -> int:
        if not step:
            return 0
        each = -4 if w and w.has("agile") else -5
        if isinstance(by, Hero):
            for r, g in by.rules("MultipleAttackPenalty", {"attack", "attack-roll", "strike-attack-roll"}, facts | by.facts() | (w.facts() if w else set())):
                each = max(each, int(by.build.value(r.get("value", each), g) or each))
        return each * min(2, step)

    def strike(self, by: Body, target: Body, w: Weapon, *, step: int | None = None, counts=1, facts=frozenset(), extra=(), reaction=False, note="", more_dice=(), quiet=False, halves=False) -> dict:
        """One Strike. `step`: how many attacks came before; `counts`: how many this one counts as. Returns the roll with "hit"."""
        step = self.struck if step is None else step
        self.struck += counts
        if not w.ranged:
            self.engaged.setdefault(target.id, set()).add(by.id)
        elif not reaction:
            self.opening(by, "shoots")
            if by.hp <= 0:
                return {"outcome": "failure", "ok": False, "crit": False, "hit": False}
        if isinstance(by, Hero) and w.pool:
            if by.sheet.used.get(w.pool, 0) >= by.vials:
                raise Cant("no vials left; an hour of gathering brings them back")
            by.sheet.used[w.pool] = by.sheet.used.get(w.pool, 0) + 1
        elif isinstance(by, Hero) and w.eats:
            self.spend_item(w.item)
        facts = set(facts) | self.facts_about(by, target, w)
        parts = [*by.to_hit(w, facts), *extra]
        if fall := self.penalty(by, w, step, facts):
            parts.append({"name": f"{'Second' if step == 1 else 'Later'} attack", "value": fall})
        if w.has("sweep") and self.struck > counts and target.id not in self.marks:
            parts = together([*parts, {"name": "Sweep", "type": "circumstance", "value": 1}])
        self.marks.add(target.id)
        ac = target.ac(facts) - (2 if "target:condition:off-guard" in facts and not target.cond("off-guard") else 0)
        name = target.name
        for unseen, dc in (("hidden", 11), ("invisible", 11), ("concealed", 5)):
            if (target.cond(unseen) or target.has(unseen)) and not any(e.get("twice") for e in by.effects):
                die, ok = self.flat_check(dc)
                if not ok:
                    self.say(f"{by.name} strikes at {name} with {w.name.lower()} but misses the {'hidden' if dc == 11 else 'blurred'} target ({die} against {dc})", by)
                    self.after_attack(by)
                    return {"outcome": "failure", "ok": False, "crit": False, "hit": False}
                break
        if isinstance(target, Hero) and self.ready(target):
            ac += self.dodge(target, w, sum(p["value"] for p in parts), ac)
        label = w.name if by.is_hero else f"{by.name}: {w.name}"
        roll = self.check(by, label, parts, ac, selectors={"attack", "attack-roll", "strike-attack-roll", *(by.selectors(w, "attack") if by.is_hero else ())}, facts=facts, edge="disadvantage" if by.cond("cursed-luck") else "none", main=not reaction)
        roll["hit"] = roll["ok"]
        verb = f"{by.name} {'hits' if roll['ok'] else 'misses'} {name} with {w.name.lower()}" + (f" ({note})" if note else "")
        if roll["crit"]:
            verb = f"{by.name} lands a critical hit on {name} with {w.name.lower()}" + (f" ({note})" if note else "")
        if roll["ok"]:
            amounts, lasting = self.weapon_damage(by, w, target, facts, roll["crit"], more_dice)
            lost = self.hurt(target, amounts, by, crit=roll["crit"], facts=facts, blockable=any(k in PHYSICAL for _, k, _ in amounts))
            roll["lost"] = lost
            down = target.id if target.hp == 0 else None
            nothing = "" if lost else f", but {self.held}"
            self.say(f"{verb}{nothing or f' for {lost}'}{', who goes down' if down and not target.is_hero else ''}", by, roll, damage=lost, target=target.id, down=down, held=bool(nothing) or None)
            if target.hp > 0:
                for formula, kind in lasting:
                    self.lasting(target, formula, kind, by)
                self.on_hit(by, target, w, roll["crit"])
        else:
            half = 0
            if halves and roll["outcome"] == "failure":
                half = self.hurt(target, [[halves // 2, w.type, True]], by, facts=facts)
            self.say(verb + (f", but still grazes for {half}" if half else self.why_missed(target, w, roll)), by, roll, target=target.id, damage=half or None, down=target.id if target.hp == 0 else None)
        self.after_attack(by)
        return roll

    def why_missed(self, target: Body, w: Weapon, roll: dict) -> str:
        """The numbers grow with the level, so what counts is how far it was from a hit."""
        if roll["total"] <= roll["target"] - 10 or roll.get("die") == 1:
            return f": the {'shot' if w.ranged else 'blow'} goes wide"
        if not isinstance(target, Hero):
            return blows.dodged(target, 0, {**roll, "total": 10 + roll["total"], "target": 10 + roll["target"]}, w.ranged)
        shield = target.shield[1]["shield"]["ac"] if target.has("raised-shield") and target.shield and target.shield_left else 0
        armor = target.armor[1]["armor"]["ac"] if target.armor else 0
        return blows.missed(roll, target, w.ranged, [(shield, f"{target.name}'s shield catches it"), (armor, f"{target.name}'s armor turns it aside")], plain=-99)

    def after_attack(self, by: Body) -> None:
        by.effects[:] = [e for e in by.effects if e["id"] != "hidden"]

    def dodge(self, hero: Hero, w: Weapon, bonus: int, ac: int) -> int:
        """Reactions that raise the armor class against one attack."""
        off = hero.sheet.auto_off
        if "feat:nimble-dodge" in hero.build.facts and "nimble-dodge" not in off:
            self.reacted.add(hero.id)
            self.say(f"{hero.name} twists out of the way", hero)
            return 2
        if "feat:reactive-shield" in hero.build.facts and "reactive-shield" not in off and hero.shield and hero.shield_left and not hero.has("raised-shield") and not w.ranged:
            self.reacted.add(hero.id)
            self.say(f"{hero.name} snaps the shield up", hero)
            self.raise_shield(hero)
            return hero.shield[1]["shield"]["ac"]
        return 0

    def weapon_damage(self, by: Body, w: Weapon, target: Body, facts: set[str], crit: bool, more_dice=()) -> tuple[list[list], list[list]]:
        """(amounts, lasting damage) of a hit."""
        out, lasting = [], []
        double = 2 if crit else 1
        if w.bonus is not None:  # a creature
            for formula, kind, *category in w.damage:
                if category and category[0] == "persistent":
                    lasting.append([formula, kind])
                else:
                    out.append([self.sum(formula) * double, kind, bool(category) and category[0] == "precision"])
            if out:
                out[0][0] = max(1, out[0][0] - by.cond("enfeebled") * (not w.ranged) + sum(m["value"] for m in together(by.boosts({"damage", "strike-damage"}, facts))))
            if crit and (deadly := w.size("deadly")):
                out.append([sum(self.tape.d(deadly) for _ in range(max(1, len(re.findall(r"^\d", str(w.damage[0][0]))) and int(str(w.damage[0][0])[0]) - 1 or 1))), w.type, False])
            if crit and (fatal := w.size("fatal")):
                out.append([self.tape.d(fatal), w.type, False])
            return out, lasting
        dice, flat = by.harm(w, facts, crit)
        for d in [*dice, *more_dice]:
            if d.get("category") == "persistent" or str(d["type"]).startswith("persistent"):
                lasting.append([f"{d['n']}d{d['sides']}", str(d["type"]).removeprefix("persistent ")])
                continue
            if d.get("slug") == "precision":  # a ranger's precision counts once a round
                if "precision" in self.marks:
                    continue
                self.marks.add("precision")
            out.append([sum(self.tape.d(d["sides"]) for _ in range(d["n"])) * (double if not d.get("crit") else 1), d["type"], d.get("category") == "precision"])
        plain = 0
        for p in flat:
            if p.get("category") == "persistent":
                lasting.append([str(p["value"]), p.get("kind") or w.type])
            elif p.get("kind") or p.get("category") == "precision":
                out.append([p["value"] * double, p.get("kind") or w.type, p.get("category") == "precision"])
            else:
                plain += p["value"]
        out[0][0] = max(1, out[0][0] + plain * double)
        if crit:
            n = by.dice_of(w)
            if deadly := w.size("deadly"):
                out.append([sum(self.tape.d(deadly) for _ in range(max(1, n - 1))), w.type, False])
            if fatal := w.size("fatal"):
                out.append([self.tape.d(fatal), w.type, False])
        if w.splash:
            out.append([w.splash, w.type, False])
        return out, lasting

    def on_hit(self, by: Body, target: Body, w: Weapon, crit: bool) -> None:
        """What a hit brings with it: poison, grabs, and a hero's special blows."""
        if isinstance(by, Hero):
            if crit and w.group and self.specialised(by, w):
                self.speciality(by, target, w)
            if w.item and (act := (self.pack.items.get(known(self.pack, by.items[w.item])[0]) or {}).get("act")) and w.eats:
                self.follow(by, target, act, "hit", crit)
            return
        for name in w.then:
            if name in ("grab", "improved-grab", "constrict", "greater-constrict"):
                if not target.cond("grabbed") and (name.startswith("improved") or self.left):
                    self.left -= not name.startswith("improved")
                    self.afflict(target, "grabbed", 1, by)
                    self.say(f"{by.name} grabs {target.name}", by, target=target.id)
            elif name in ("knockdown", "improved-knockdown", "trip"):
                if not target.cond("prone") and (name.startswith("improved") or self.left):
                    self.left -= not name.startswith("improved")
                    r = self.check(by, f"{by.name}: Knockdown", by.stat("athletics"), target.dc("reflex"), main=False)
                    if r["ok"]:
                        self.afflict(target, "prone", 1, by)
                    self.say(f"{by.name} {'knocks' if r['ok'] else 'fails to knock'} {target.name} to the ground", by, r, target=target.id)
            elif act := next((a for a in by.info.get("acts", []) if slug(a["name"]) and name.endswith(slug(a["name"]))), None):
                if act.get("check", {}).get("stat") in ("fortitude", "reflex", "will"):
                    self.power(by, act, [target], said=False)

    SPECIAL_GROUPS = {"axe", "flail", "hammer", "knife", "sword", "spear", "bow", "pick", "brawling", "polearm", "firearm", "dart", "crossbow", "sling"}

    def specialised(self, by: Hero, w: Weapon) -> bool:
        facts = by.facts() | w.facts() | {f"item:proficiency:rank:{by.rank_with(w)}"}
        from .values import holds
        return any(r["key"] == "CriticalSpecialization" and holds(by.build.filled(r.get("predicate"), g), facts) for r, g in by.build.mods)

    def speciality(self, by: Hero, target: Body, w: Weapon) -> None:
        match w.group:
            case "sword":
                self.afflict(target, "off-guard", 1, by, 1)
            case "flail" | "hammer":
                if not self.save(target, "fortitude" if w.group == "hammer" else "reflex", by.class_dc(), by)["ok"]:
                    self.afflict(target, "prone", 1, by)
                    self.say(f"The blow throws {target.name} to the ground", by, target=target.id)
            case "knife" | "dart":
                self.lasting(target, "1d6", "bleed", by)
            case "spear":
                self.afflict(target, "clumsy", 1, by, 1)
            case "brawling" | "firearm" | "sling":
                if not self.save(target, "fortitude", by.class_dc(), by)["ok"]:
                    self.afflict(target, "slowed" if w.group == "brawling" else "stunned", 1, by, 1)
            case "pick":
                self.hurt(target, [[2 * by.dice_of(w), w.type, False]], by)

    # --- powers with a save, for both sides ---

    def follow(self, by: Body, target: Body, act: dict, key: str, crit=False) -> str:
        """The conditions and lasting damage of one outcome of an act or spell. Returns words for the telling."""
        degree = act.get("degrees", {}).get(key) or {}
        words = []
        given = degree.get("conditions") if degree else act.get("conditions") if key in ("hit", "f", "cf") else None
        best: dict[str, list] = {}
        for c in given or []:
            if c[0] not in best or (crit and c[1] > best[c[0]][1]):
                best[c[0]] = c
        for name, value, *rounds in best.values():
            rounds = rounds[0] if rounds else None
            if rounds == -1:
                rounds = act.get("lasts") or 10
            if name in ("unconscious", "dying") and not act.get("sleep"):
                continue
            if word := self.afflict(target, name, value, by, rounds if rounds is not None or name in ("frightened", "prone", "sickened", "drained", "stunned", "wounded") else act.get("lasts") or 10):
                words.append(word)
        for formula, kind in degree.get("more", []):
            words.append(f"{self.hurt(target, [[self.sum(formula), kind, False]], by)} {kind} damage")
        if degree.get("push"):
            words.append("pushed back")
        return ", ".join(words)

    def power(self, by: Body, act: dict, targets: list[Body], *, dc: int | None = None, name="", said=True, damage: list | None = None, facts=frozenset()) -> None:
        """Everyone aimed at rolls a save; damage and conditions follow from each outcome."""
        name = name or act["name"]
        check = act.get("check") or {}
        stat = check.get("stat")
        dc = dc or check.get("dc") or (by.class_dc() if by.is_hero else by.spell_numbers()[1])
        formulas = damage if damage is not None else [d for d in act.get("damage", []) if d[1] != "healing"]
        if not formulas and act.get("degrees") is None and not act.get("conditions"):
            formulas = []
        rolled = [[self.sum(f, by.build.look if by.is_hero else (lambda p: 0)), k] for f, k, *_ in formulas if not _ or _[0] != "persistent"]
        lasting = [[f, k] for f, k, *_ in formulas if _ and _[0] == "persistent"]
        if said:
            self.say(f"{by.name} uses {name}", by)
        for t in targets:
            r = self.save(t, stat, dc, by, facts | {f"item:trait:{x}" for x in act.get("traits", [])} | set(act.get("traits", []))) if stat in ("fortitude", "reflex", "will") else {"outcome": "failure", "ok": False, "crit": False}
            if r.get("immune"):
                self.say(f"{t.name} is immune to it", t, target=t.id)
                continue
            key = KEYS[r["outcome"]]
            part = act.get("degrees", {}).get(key, {}).get("damage")
            share = part if isinstance(part, (int, float)) else {"cs": 0, "s": 0.5, "f": 1, "cf": 2}[key]
            lost = self.hurt(t, [[int(n * share), k, False] for n, k in rolled], by, crit=key == "cf") if rolled else 0
            if share >= 1 and t.hp > 0:
                for f, k in lasting:
                    self.lasting(t, f, k, by)
            words = self.follow(by, t, act, key) if t.hp > 0 else ""
            fate = {"cs": "shrugs it off", "s": "mostly withstands it", "f": "is caught by it", "cf": "is caught by its full force"}[key]
            self.say(f"{t.name} {fate}" + (f" for {lost}" if lost else "") + (f": {words}" if words else "") + (", and goes down" if t.hp == 0 and not t.is_hero else ""), t, r if r.get("die") else None, damage=lost or None, target=t.id, down=t.id if t.hp == 0 else None)

    # --- shield, hiding and other small things ---

    def raise_shield(self, body: Hero) -> None:
        self.add(body, {"id": "raised-shield", "name": "Raised shield", "quiet": True, "facts": ["self:effect:raise-a-shield"]}, body, 1, ends="start")

    def spend_item(self, key: str) -> None:
        self.spent_items.append(key)
        if item := self.hero.items.get(key):
            if self.spent_items.count(key) > item.count:
                raise Cant(f"no {item.name.lower()} left")

    # --- turns ---

    def begin(self, ambush=False) -> None:
        hero = self.hero
        if hero.able:
            parts = hero.stat("stealth" if ambush else "perception")
            parts = together([*parts, *hero.flat({"initiative"}, set())])
            mine = self.check(hero, "Initiative", parts, 0, main=False, rescue=False)["total"]
        else:
            mine = 0
        best = max((sum(p["value"] for p in b.stat("perception")) for b in self.foes), default=0)
        theirs = self.tape.d(20) + best
        self.first = "party" if ambush or mine >= theirs else "foes"
        self.initiative = {"player": mine, "enemy": theirs, "first": "player" if self.first == "party" else "enemy"}
        whose = "the party" if len(self.party) > 1 else hero.name
        self.say(f"The fight begins; {hero.name} strikes unseen" if ambush else f"The fight begins; {whose} acts first" if self.first == "party" else "The fight begins; the enemy acts first", hero)

    def run(self, uses: list[dict]) -> None:
        """The whole round."""
        starting = self.fighting and self.round == 0 and bool(self.foes)
        if starting:
            self.begin(ambush=bool(uses) and self.hero.has("hidden"))
        self.round += self.fighting
        self.reacted = set()
        for side in ("party", "foes") if self.first == "party" or not self.fighting else ("foes", "party"):
            if side == "party":
                self.hero_turn(uses)
                if self.fighting and not self.dead:
                    for b in [b for b in self.alive("party") if not b.is_hero]:
                        self.creature_turn(b)
            elif self.fighting and not self.dead:
                for b in self.foes:
                    self.creature_turn(b)
        if self.fighting and not self.foes:
            self.finish_fight()

    def finish_fight(self) -> None:
        self.fighting, self.round = False, 0
        for b in self.bodies:
            for e in list(b.effects):
                if e.get("lasting") or e.get("rounds") is not None or set(e.get("cond", {})) & (HOLDS | {"prone", "frightened", "off-guard", "stunned", "slowed", "fleeing"}) or e.get("fight") or e["id"] in ("exposed", "hidden", "disarmed"):
                    b.effects.remove(e)
        if self.hero.hp == 0 and not self.dead and not self.others(self.hero):
            self.wake(self.hero)

    def start_turn(self, body: Body) -> None:
        self.active, self.struck, self.marks = body, 0, set()
        self.tick(body, "start")
        self.left = 3 + bool(body.cond("quickened"))
        lost = body.cond("slowed")
        if stunned := body.cond("stunned"):
            lost = max(lost, stunned)
            self.relieve(body, "stunned", self.left)
        self.left = max(0, self.left - lost)
        for t, near in self.engaged.items():
            near.discard(body.id)

    def end_turn(self, body: Body) -> None:
        for e in list(body.effects):
            if e.get("lasting") and body.hp > 0:
                formula, kind = e["lasting"]
                lost = self.hurt(body, [[self.sum(formula), kind, False]], None)
                die, ok = self.flat_check(STEADY)
                if ok and e in body.effects:
                    body.effects.remove(e)
                self.say(f"{body.name} {'bleeds' if kind == 'bleed' else 'suffers from the lasting ' + kind} for {lost}" + ("; then it stops" if ok else "") + (", and goes down" if body.hp == 0 and not body.is_hero else ""), body, damage=lost, target=body.id, down=body.id if body.hp == 0 else None)
        self.relieve(body, "frightened", 1)
        self.tick(body, "end")
        self.marks.discard("precision")

    def hero_turn(self, uses: list[dict]) -> None:
        hero = self.hero
        self.start_turn(hero)
        if hero.hp == 0:
            self.recovery(hero)
            if hero.hp == 0 or self.dead:
                return self.end_turn(hero)
        if helpless := sorted(hero.conditions & HELPLESS) or (["stunned"] if not self.left else []):
            if uses:
                self.say(f"{hero.name} can't act: {', '.join(helpless)}", hero)
            return self.end_turn(hero)
        wants = [u.get("id") for u in uses]
        if hero.cond("prone") and self.fighting and "basic:stand" not in wants and self.left > 1:
            self.left -= 1
            self.relieve(hero, "prone")
            self.say(f"{hero.name} gets back up", hero)
        for use in uses:
            if hero.hp == 0:
                break
            try:
                self.use(use)
            except Cant as exc:
                self.failed = True
                self.say(f"{hero.name} can't do that: {exc}", hero, refused=True)
        if self.fighting and hero.able and self.foes and uses:
            self.use_rest(wants)
        self.end_turn(hero)

    def use_rest(self, wants: list) -> None:
        """Actions the player left open go into what a sensible fighter would do: strike once more, raise the shield."""
        hero = self.hero
        if "leftover" in hero.sheet.auto_off or not any(str(w).startswith(("attack:", "do:")) for w in wants) or not self.struck and not self.tried:
            return
        ways = hero.weapons()
        w, target = self.last or (self.best_weapon(hero), min(self.foes, key=lambda b: b.hp))
        w = w and ways.get(w.key)
        for _ in range(3):
            if self.left < 1 or not self.foes or not hero.able:
                return
            if target.hp <= 0:
                target = min(self.foes, key=lambda b: b.hp)
            shield = hero.shield and hero.shield_left and not hero.has("raised-shield")
            if w and self.struck < (1 if w.reload else 2) and not (w.pool or w.eats and self.spent_items.count(w.item) >= hero.items[w.item].count):
                self.left -= 1
                self.strike(hero, target, w)
            elif shield:
                self.left -= 1
                self.raise_shield(hero)
                self.say(f"{hero.name} raises the shield", hero)
            elif w and self.struck < 3 and w.has("agile") and not w.reload:
                self.left -= 1
                self.strike(hero, target, w)
            else:
                return

    last: tuple | None = None
    tried = False  # something was tried against an enemy this turn, such as a feint or a trip

    def pay(self, n: int) -> None:
        if not self.fighting:
            return
        if n > 3:
            raise Cant("it takes too long for a fight")
        if n > self.left:
            raise Cant(f"not enough actions left ({n} needed, {self.left} left)" if self.left else "no actions left this turn")
        self.left -= n

    # --- the others ---

    def creature_turn(self, body: Creature) -> None:
        if body.hp == 0 or not self.fighting:
            return
        self.start_turn(body)
        if lost := sorted(body.conditions & HELPLESS) or (["stunned"] if not self.left else []):
            self.say(f"{body.name} loses the turn ({', '.join(lost)})", body)
        elif body.cond("fleeing"):
            self.say(f"{body.name} runs from the danger", body)
        elif body.cond("confused"):
            mates = [b for b in self.bodies if b is not body and b.hp > 0]
            self.strikes(body, mates[self.tape.d(len(mates)) - 1]) if mates else None
        else:
            self.recover(body)
            pick = self.picks.get(body.id) if body.side == "party" else None
            self.member_acts(body, pick) if pick else self.creature_acts(body)
        if body.hp > 0:
            self.end_turn(body)

    def recover(self, body: Creature) -> None:
        """Gets up, breaks free and shakes off what an action can end."""
        if body.cond("prone") and self.left:
            self.left -= 1
            self.relieve(body, "prone")
            self.say(f"{body.name} gets back up", body)
        held = next((e for e in body.effects if set(e.get("cond", {})) & HOLDS), None)
        if held and self.left and (by := self.body(held.get("by", ""))):
            self.left -= 1
            self.struck += 1
            r = self.check(body, f"{body.name}: Break free", body.stat("athletics"), held.get("dc") or by.dc("athletics"), main=False)
            if r["ok"]:
                body.effects.remove(held)
            self.say(f"{body.name} {'breaks free' if r['ok'] else 'struggles but stays held'}", body, r)
        if body.cond("sickened") and self.left > 1:
            self.left -= 1
            if (r := self.save(body, "fortitude", by_level(LEVEL_DC, self.hero.level), None))["ok"]:
                self.relieve(body, "sickened", 2 if r["crit"] else 1)

    def pick_target(self, body: Creature) -> Body | None:
        there = [b for b in self.others(body) if b.hp > 0 and not b.has("out-of-reach")]
        if not there:
            return None
        taunt = next((e for e in body.effects if e["id"] == "taunted"), None)
        if taunt and (t := self.body(taunt["by"])) in there:
            return t
        target = there[self.tape.d(len(there)) - 1] if len(there) > 1 else there[0]
        guard = next((b for b in there if any(e["id"] == "guarding" and e.get("who") == target.id for e in b.effects)), None)
        return guard or target

    def creature_acts(self, body: Creature) -> None:
        target = self.pick_target(body)
        if not target:
            return
        ways = self.powers(body)
        if ways and self.left >= 2 and (self.round <= 1 or self.tape.d(2) == 1):
            way = ways[self.tape.d(len(ways)) - 1] if len(ways) > 1 else ways[0]
            self.use_power(body, way, target)
            target = target if target.hp > 0 else self.pick_target(body)
            if not target:
                return
        self.strikes(body, target)

    def powers(self, body: Creature) -> list[dict]:
        """Spells and special abilities a creature can use now, as {id, name, target, cost}."""
        out = []
        for i, (id_, rank, uses, kind, cantrip) in enumerate(body.casts.get("spells", [])):
            s = self.pack.spells.get(id_)
            if not s or cost_of(s["time"]) not in (1, 2, 3) or not cantrip and body.stats.used.get(f"spell:{i}", 0) >= max(1, uses or 1):
                continue
            heals = any(d.get("heals") for d in s.get("damage", {}).values())
            if s.get("damage") or (s.get("save") and s.get("degrees")):
                out.append({"id": f"spell:{i}", "name": s["name"], "target": "ally" if heals and "undead" not in body.traits else "enemy", "cost": max(2, cost_of(s["time"]))})
        for i, a in enumerate(body.info.get("acts", [])):
            if a.get("cost") in ("1", "2", "3") and (a.get("check") or {}).get("stat") in ("fortitude", "reflex", "will") and (a.get("damage") or a.get("degrees") or a.get("conditions")) and not body.stats.used.get(f"act:{i}"):
                if re.search(r"Requirements|Grabbed|Restrained", a.get("text", "")[:60]):
                    continue
                out.append({"id": f"act:{i}", "name": a["name"], "target": "enemy", "cost": int(a["cost"])})
        return out

    def use_power(self, body: Creature, way: dict, target: Body) -> None:
        self.left = max(0, self.left - way["cost"])
        kind, i = way["id"].split(":")
        body.stats.used[way["id"]] = body.stats.used.get(way["id"], 0) + 1
        side = self.others(body)
        if kind == "spell":
            id_, rank, *_ = body.casts["spells"][int(i)]
            spell = self.pack.spells[id_]
            if way["target"] == "ally":
                target = min(self.alive(body.side), key=lambda b: b.hp / max(1, b.max_hp))
            self.opening(body, "casts a spell") if "manipulate" in spell["traits"] else None
            if body.hp > 0:
                self.resolve_spell(body, id_, spell, max(rank, spell["rank"]), [target] if not spell.get("area") or way["target"] == "ally" else side[:6])
            return
        act = body.info["acts"][int(i)]
        wide = act.get("area") or re.search(r"\b(cone|burst|line|emanation|all creatures|each creature)\b", act.get("text", ""))
        self.power(body, act, side[:6] if wide else [target])

    def strikes(self, body: Creature, target: Body, most=2) -> None:
        ways = body.weapons()
        melee = [w for w in ways.values() if not w.ranged]
        best = max(melee or list(ways.values()), key=lambda w: (w.bonus, self.average(body, w)))
        light = next((w for w in melee if w.has("agile")), best)
        for i in range(most):
            if self.left < 1 or body.hp <= 0:
                return
            if target.hp <= 0:
                if not (target := self.pick_target(body)):
                    return
            self.left -= 1
            self.strike(body, target, best if i == 0 else light, step=self.struck)

    # --- companions ---

    def member_options(self, body: Creature) -> list[dict]:
        """What a party member can choose from: {id, name, target}."""
        if not body.able:
            return []
        out = [{"id": "attack", "name": f"attack with {next(iter(body.weapons().values())).name}", "target": "enemy"}]
        out += [{"id": p["id"], "name": f"{'cast' if p['id'].startswith('spell') else 'use'} {p['name']}", "target": p["target"]} for p in self.powers(body)]
        others = [b for b in self.bodies if b.side == "party" and b is not body]
        if others:
            out += [{"id": "protect", "name": "stand in front of someone and take the attacks meant for them, with one attack of their own", "target": "ally"}, {"id": "help", "name": "give someone an opening for their next attack", "target": "ally"}]
        if any(b.hp == 0 for b in others):
            out.append({"id": "tend", "name": "bring someone who is down back to their feet", "target": "ally"})
        return [*out, {"id": "dodge", "name": "only defend themselves", "target": ""}, {"id": "fall_back", "name": "get out of reach", "target": ""}]

    def member_acts(self, body: Creature, pick: dict) -> None:
        act, target = pick.get("act", ""), self.body(pick.get("target", ""))
        if pick.get("refuses"):
            self.say(f"{body.name} doesn't do what was asked" + (f": {pick['why']}" if pick.get("why") else ""), body, story=True)
        way = next((p for p in self.powers(body) if p["id"] == act), None)
        friend = target if target and target.side == "party" and target is not body else self.hero
        foe = target if target and target.side == "foes" and target.hp > 0 else None
        if way:
            t = (foe or self.pick_target(body)) if way["target"] == "enemy" else friend
            return self.use_power(body, way, t) if t else None
        if act == "protect":
            self.add(body, {"id": "guarding", "name": f"Guarding {friend.name}", "who": friend.id, "quiet": True}, body, 1, ends="start")
            self.say(f"{body.name} stands in front of {friend.name}", body)
            if t := foe or self.pick_target(body):
                self.strikes(body, t, 1)
        elif act == "help":
            self.add(friend, {"id": "aided", "name": f"{body.name}'s help", "next": True, "value": 1 + (body.level >= 7), "type": "circumstance", "next_on": ["attack-roll"], "quiet": True}, body, 1)
            self.say(f"{body.name} gives {friend.name} an opening", body)
        elif act == "tend":
            down = target if target and target.hp == 0 else next((b for b in self.bodies if b.side == "party" and b.hp == 0), None)
            if down:
                healed = self.heal(down, max(1, self.sum("1d8") + body.level), body)
                self.say(f"{body.name} gets {down.name} back on their feet", body, heal=healed, target=down.id)
        elif act in ("dodge", "fall_back"):
            self.add(body, {"id": "guarded", "name": "On guard", "mods": [{"on": ["ac"], "value": 2, "type": "circumstance"}], "quiet": True}, body, 1, ends="start")
            if act == "fall_back":
                self.add(body, {"id": "out-of-reach", "name": "Out of reach", "quiet": True}, body, 1, ends="start")
            self.say(f"{body.name} {'only defends' if act == 'dodge' else 'gets out of reach'}", body)
        elif t := foe or self.pick_target(body):
            self.strikes(body, t)

    # --- rest ---

    def short_rest(self, hero: Hero) -> int:
        """An hour of tending wounds, repairing the shield and gathering focus."""
        before = hero.hp
        rank = hero.ranks.get("medicine", 0)
        self.relieve(hero, "wounded")
        if hero.hp == 0:
            self.wake(hero)
        dice, more = (4, (0, 0, 10, 30, 50)[rank]) if rank else (2, 0)
        for _ in range(2 if rank else 1):
            if hero.hp < hero.max_hp:
                self.heal(hero, self.sum(f"{dice}d8") + more)
        hero.sheet.used = {k: v for k, v in hero.sheet.used.items() if k != "focus" and not k.startswith(("hour:", "shield:"))}
        hero.effects[:] = [e for e in hero.effects if e.get("until") is None or e["until"] > self.now + 60]
        hero.effects[:] = [e for e in hero.effects if not e.get("lasting") and not set(e.get("cond", {})) & {"frightened", "sickened", "prone", "stunned", "slowed", "grabbed", "restrained", "off-guard", "dazzled"}]
        return hero.hp - before

    def long_rest(self, hero: Hero) -> int:
        before = hero.hp
        self.relieve(hero, "wounded")
        self.relieve(hero, "doomed", 1)
        self.relieve(hero, "drained", 1)
        hero.effects[:] = [e for e in hero.effects if set(e.get("cond", {})) & {"doomed", "drained"} or (e.get("until") or 0) > self.now + 1440]
        if hero.hp == 0:
            hero.hp = 1
        hero.sheet.used = {k: v for k, v in hero.sheet.used.items() if k.startswith("item:")}
        hero.sheet.temp_hp, hero.sheet.dying = 0, 0
        hero.sheet.hero_points = max(1, hero.sheet.hero_points)
        got = max(1, hero.attributes["con"]) * hero.level
        hero.hp = min(hero.max_hp, hero.hp + (hero.max_hp if "long-rest-half" not in hero.sheet.auto_off else got))
        return hero.hp - before

    # --- numbers for skills ---

    def level_dc(self, level: int) -> int:
        return by_level(LEVEL_DC, level)

    def skill_dc(self, body: Body, name: str) -> int:
        return body.dc(name)


def shown(formula: str, build) -> str:
    try:
        return show(formula, build.look)
    except (ValueError, TypeError):
        return str(formula)

