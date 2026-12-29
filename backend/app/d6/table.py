"""One round of OpenD6, played out: attacks, defences, wounds, the Force, and what everyone else does."""
import re

from .. import blows
from .dice import code, passive, pips, throw
from .people import WHOLE, WOUNDS, Body, Hero, Npc, Weapon

BASE = 10  # to hit someone who doesn't defend themselves
MOST = 4  # actions in one round; each one beyond the first takes a die from all
DEFENCES = {"dodge": "dodge", "parry": "melee combat", "block": "brawling"}
MEDICINE = {1: 10, 2: 15, 3: 15, 4: 20, 5: 30}
HEALS = ((30, 18), (25, 15), (20, 12), (15, 9), (10, 6), (5, 3))
AWARD = {"trained": 1, "dangerous": 2, "monstrous": 3}
COMBAT = ("firearms", "missile weapons", "throwing", "melee combat", "brawling")
MIND = {"read-feelings", "mind-influence", "dominate"}


class Table:
    def __init__(self, pack, hero: Hero, bodies: list[Body], tape, *, fighting=False, round_=0, first="party", relaxed=False, unskilled=5):
        self.pack, self.hero, self.bodies, self.tape = pack, hero, bodies, tape
        self.fighting, self.round, self.first, self.relaxed, self.unskilled = fighting, round_, first, relaxed, unskilled
        self.events: list[dict] = []
        self.main: dict | None = None
        self.guard: dict | None = None  # the roll of a defence, shown if there was no other
        self.initiative: dict | None = None
        self.failed = False
        self.taken = 0
        self.points = 0  # Character Points earned
        self.spent_items: list[str] = []
        self.picks: dict = {}
        self.sums: list[str] = []
        self.blow = ""  # what the dice of the newest damage are made of

    foes = property(lambda self: [b for b in self.bodies if b.side == "foes"])
    party = property(lambda self: [b for b in self.bodies if b.side == "party"])

    def body(self, id_: str) -> Body | None:
        return next((b for b in self.bodies if b.id == id_), None)

    def say(self, text: str, body: Body, roll: dict | None = None, **more) -> None:
        more |= blows.weight(self, more)
        if self.sums:  # how it was reckoned: for the player's questions, never for the narrator
            more["sums"], self.sums = " ".join(self.sums), []
        self.events.append({"text": text, "side": body.side, **({"roll": roll} if roll else {}), **{k: v for k, v in more.items() if v not in (None, 0, "")}})

    # --- rolling ---

    def roll(self, body: Body, name: str, skill: str, target: int, *, extras=(), change=0, points=0, own=True, extra_dice=0) -> dict:
        """A skill or attribute against a number. `change`: pips more or less, before the roll."""
        n = body.total(skill) + extra_dice
        if body.fate and own:
            n *= 2
        penalty = 3 * (body.hindered + body.actions - 1)
        whole = n + change - penalty
        n = max(3, whole) if body.total(skill) > 0 else max(0, whole)
        made = self.made_of(body, skill, change, own)
        extras = [e for e in [*body.bonuses(skill), *extras] if e["value"]]
        thrown = throw(self.tape, n, self.pay(body, points))
        total = thrown["total"] + sum(e["value"] for e in extras)
        short = target - total
        if short > 0 and body.is_hero and not points and short <= 4 and "character-points" not in body.sheet.auto_off and self.pay(body, 1):
            more = throw(self.tape, 0, 1)
            thrown["bought"] = more["bought"]
            total += more["total"]
        ok = total >= target
        faces = [*thrown["dice"], *thrown["wild"], *thrown.get("bought", [])]
        outcome = "critical failure" if thrown["slip"] and not ok else "critical success" if ok and total >= target + 15 else "success" if ok else "failure"
        return {"skill": name, "code": thrown["code"], "dice": faces, "plain": thrown["dice"], "wild": thrown["wild"], "bought": thrown.get("bought", []), "slip": thrown["slip"], "made": made, "die": total - sum(e["value"] for e in extras), "edge": "none", "bonuses": extras, "total": total, "target": target, "outcome": outcome, "ok": ok}

    def made_of(self, body: Body, skill: str, change=0, own=True) -> str:
        """Where the dice of a roll come from: "Agility 2D, Swift Body +1D, 3 actions in this round -2D = 1D"."""
        signed = lambda n: ("+" if n > 0 else "-") + code(abs(n)) if abs(n) >= 3 else f"{n:+d}"  # noqa: E731
        home = skill if skill in self.pack.attributes else self.pack.skills[skill]["attribute"]
        start, name = (body.totals[skill], self.name_of(skill)) if skill in body.totals else (body.attributes.get(home, 0), self.name_of(home))
        parts, n = [f"{name} {code(start)}"], start
        for e in body.effects:
            if more := (e.get("attribute") or {}).get(home, 0):
                parts.append(f"{e['name']} {signed(more)}")
                n += more
        if other := body.total(skill) - n:  # lent by a power, or taken by heavy armor
            lent = next((e["name"] for e in body.effects if (e.get("skill") or {}).get(skill)), "") if other > 0 else "heavy armor"
            parts.append(f"{lent or 'other'} {signed(other)}")
            n += other
        if body.fate and own:
            parts.append(f"Fate Point +{code(n)}")
            n *= 2
        if change:
            parts.append(f"{'aim or circumstances' if change > 0 else 'circumstances'} {signed(change)}")
        if pain := body.hindered - bool(body.has("stunned")):
            parts.append(f"{WOUNDS[body.wound]} -{pain}D")
        if body.has("stunned"):
            parts.append("stunned -1D")
        if body.actions > 1:
            parts.append(f"{body.actions} actions in this round -{body.actions - 1}D")
        n += change - 3 * (body.hindered + body.actions - 1)
        if len(parts) == 1:
            return parts[0]
        return f"{', '.join(parts)} = {code(n) if n >= 3 else '1D, as no roll goes below that' if body.total(skill) > 0 else code(n)}"

    def pay(self, body: Body, points: int) -> int:
        """Takes Character Points, as far as there are any. Returns how many."""
        if not points or not body.is_hero:
            return 0
        paid = min(points, body.sheet.character_points)
        body.sheet.character_points -= paid
        return paid

    def sum(self, n: int) -> int:
        return throw(self.tape, n)["total"] if n > 0 else 0

    def name_of(self, skill: str) -> str:
        return (self.pack.skills.get(skill) or self.pack.attributes[skill])["name"]

    # --- the round ---

    def run(self, uses: list[dict]) -> None:
        hero = self.hero
        if self.fighting and not self.round:
            self.round = 1
            self.roll_initiative()
        if self.fighting and self.first == "foes":
            self.side_acts("foes")
        self.hero_acts(uses)
        self.main = self.main or self.guard
        if self.fighting and self.standing("foes"):
            self.side_acts("party")
        if self.fighting and self.first != "foes":
            self.side_acts("foes")
        for b in self.bodies:
            b.defending, b.fate, b.actions, b.cover = None, False, 1, 0
        self.pass_round()
        if self.fighting and not self.standing("foes"):
            self.win()
        elif self.fighting and not self.standing("party"):
            hero.noted = 6  # beaten; the setting for defeat says what that means
        elif self.fighting:
            self.round += 1
        if hero.up and hero.sheet.dying:
            hero.sheet.dying = 0

    def standing(self, side: str) -> list[Body]:
        return [b for b in self.bodies if b.side == side and b.up]

    def roll_initiative(self) -> None:
        best = max(self.foes, key=lambda b: b.total("perception"), default=None)
        if not best:
            return
        quick = max(self.hero.total("perception"), (self.hero.has("danger-sense") or {}).get("skill", {}).get("search", 0)) + self.hero.quick
        mine, theirs = self.sum(quick), self.sum(best.total("perception"))
        self.first = "party" if mine >= theirs else "foes"
        self.initiative = {"player": mine, "enemy": theirs, "first": "player" if mine >= theirs else "enemy"}
        self.say(f"{self.hero.name} is quicker" if mine >= theirs else f"{best.name} is quicker", self.hero if mine >= theirs else best)

    def side_acts(self, side: str) -> None:
        for b in list(self.bodies):
            if b.side != side or b.is_hero or not b.up:
                continue
            if self.fighting and not self.standing("party" if side == "foes" else "foes"):
                return
            if e := b.has("prone"):
                b.effects.remove(e)
                self.say(f"{b.name} gets back up", b)
            elif side == "party" and (pick := self.picks.get(b.id)):
                self.member_acts(b, pick)
            else:
                self.npc_acts(b)

    def pass_round(self) -> None:
        for b in self.bodies:
            for e in list(b.effects):
                if e.get("rounds") is None:
                    continue
                e["rounds"] = e["rounds"] - 1 if self.fighting else 0
                if e["rounds"] <= 0:
                    b.effects.remove(e)
                    if b.is_hero and not e.get("quiet"):
                        self.say(f"{e['name']} ends", b)

    def add(self, body: Body, effect: dict) -> None:
        body.effects[:] = [e for e in body.effects if e["id"] != effect["id"]]
        body.effects.append(effect)

    def finish_fight(self) -> None:
        self.fighting, self.round = False, 0
        for b in self.bodies:
            b.effects[:] = [e for e in b.effects if e["id"] not in ("stunned", "prone", "aiming", "guarding")]

    def win(self) -> None:
        self.points += min(3, sum(AWARD.get(b.threat, 0) for b in self.foes) or 1)
        self.finish_fight()

    # --- the player ---

    def hero_acts(self, uses: list[dict]) -> None:
        hero = self.hero
        if not hero.up:
            return self.lie_down()
        if e := hero.has("prone"):
            hero.effects.remove(e)
        full = any(u["id"] == "basic:full-defence" for u in uses)
        plan: list[dict] = []
        for u in [u for u in uses if u["id"] == "basic:full-defence"][:1] if full else uses:
            plan += [u] * max(1, min(MOST, int(u.get("times") or 1)))
        if self.fighting and plan and not full and "defend" not in hero.sheet.auto_off and not any(u["id"].removeprefix("basic:") in DEFENCES for u in plan) and len(plan) < MOST and self.standing("foes"):
            plan.insert(0, {"id": "basic:dodge"})
        if len(plan) > MOST:
            self.say(f"There is no time for more than {MOST} things at once", hero)
            plan = plan[:MOST]
        hero.actions = max(1, len(plan))
        if any("fate" in u.get("riders", []) for u in plan) and hero.sheet.fate_points > 0:
            hero.sheet.fate_points -= 1
            hero.fate = True
            self.say(f"{hero.name} spends a Fate Point: everything they have goes into this moment", hero)
        for u in sorted(plan, key=lambda u: u["id"].removeprefix("basic:") not in (*DEFENCES, "full-defence", "cover")):  # defending comes first
            if hero.up:
                self.use(u)

    def use(self, u: dict) -> None:
        kind, _, what = u["id"].partition(":")
        points = next((int(r[2:] or 1) for r in u.get("riders", []) if re.fullmatch(r"cp\d?", r)), 0)
        targets = [b for t in u.get("targets", []) if (b := self.body(t))]
        if kind == "check":
            return self.check(u, points)
        if kind == "attack":
            return self.hero_attack(what, targets, points)
        if kind == "power":
            return self.power(self.hero, what, targets, points, u)
        if kind == "item":
            return self.use_item(what, targets, points)
        if what in DEFENCES or what == "full-defence":
            return self.defend(self.hero, what, points)
        if what == "aim":
            now = min(9, self.hero.summed("aim") + 3)
            self.add(self.hero, {"id": "aiming", "name": "Aiming", "aim": now, "rounds": 3, "quiet": True})
            self.say(f"{self.hero.name} takes aim", self.hero)
        elif what == "cover":
            self.hero.cover = 6
            self.say(f"{self.hero.name} takes cover", self.hero)
        elif what == "tend":
            self.tend(self.hero, targets[0] if targets else self.hero, points)
        elif what == "move":
            self.say(f"{self.hero.name} moves", self.hero)
        else:
            self.fail(f"{self.hero.name} can't do that")

    def fail(self, text: str) -> None:
        self.failed = True
        self.say(text, self.hero)

    def remember(self, roll: dict) -> None:
        self.main = self.main or roll

    def check(self, u: dict, points: int) -> None:
        hero, name = self.hero, u["skill"]
        low = name.casefold()
        skill = next((k for k, s in self.pack.skills.items() if s["name"].casefold() == low), "") or next((k for k, a in self.pack.attributes.items() if low.startswith(a["name"].casefold())), "perception")
        target, extras = int(u["dc"]), list(u.get("extra", []))
        if skill in self.pack.skills and skill not in hero.trained and self.unskilled:
            extras.append({"name": "unskilled", "value": -self.unskilled})
        change = {"advantage": 3, "disadvantage": -3}.get(u.get("edge", ""), 0)
        roll = self.roll(hero, self.name_of(skill), skill, target, extras=extras, change=change, points=points)
        if change:
            roll["helped"] = ["better circumstances" if change > 0 else "worse circumstances"]
        self.remember(roll)
        self.say(f"{hero.name} tries {self.name_of(skill)}: {roll['outcome']}", hero, roll)
        if not roll["ok"] and u.get("harm"):
            self.hurt(hero, pips(u["harm"]), "the mishap")

    def defend(self, body: Body, how: str, points=0) -> None:
        full = how == "full-defence"
        skill = max(DEFENCES.values(), key=body.total) if full else DEFENCES[how]
        if how == "parry" and not any(w.skill == "melee combat" for w in body.weapons().values()):
            skill = "brawling"
        roll = self.roll(body, self.name_of(skill), skill, BASE, points=points, extras=[{"name": "nothing but defence", "value": 10}] if full else [])
        body.guard_with = {"parry": "parries", "block": "blocks"}.get(how, "dodges")
        body.defending = max(roll["total"], BASE)  # kinder than the book, where a bad roll is worse than standing still
        if body.is_hero:
            self.guard = roll
            self.say(f"{body.name} {'does nothing but stay out of harm' if full else {'dodge': 'dodges', 'parry': 'parries', 'block': 'blocks'}[how]}", body, roll)

    def hero_attack(self, key: str, targets: list[Body], points: int) -> None:
        w = self.hero.weapons().get(key)
        if not w:
            return self.fail(f"{self.hero.name} doesn't have that weapon in hand")
        there = [t for t in targets if t.up and t is not self.hero] or self.standing("foes")[:1]
        if not there:
            return self.fail(f"There is nobody left to attack with {w.name}")
        self.remember(self.attack(self.hero, w, there[0], points))

    # --- attacks ---

    def attack(self, by: Body, w: Weapon, at: Body, points=0) -> dict:
        extras, target = [], at.defending if at.defending is not None else BASE
        saved_by = [(at.cover if w.ranged else 0, f"it hits what {at.name} hides behind"), (target - BASE, f"{at.name} {at.guard_with} it")]
        if at.has("prone") or not at.up:
            target = min(target, 5 if not w.ranged else BASE)
        if w.ranged and at.cover:
            target += at.cover
        size = at.scale - by.scale
        if size > 0:
            extras.append({"name": "big target", "value": size})
        target = max(3, target - min(0, size))
        if by.is_hero and w.skill not in by.trained and self.unskilled:
            extras.append({"name": "unskilled", "value": -self.unskilled})
        aim = by.summed("aim") if w.ranged else 0
        by.effects[:] = [e for e in by.effects if e["id"] != "aiming"]
        roll = self.roll(by, self.name_of(w.skill), w.skill, target, extras=extras, change=aim, points=points)
        with_ = f"with {w.name.lower()}" if by.is_hero or w.item else f"with {w.name}"
        if w.eaten and by.is_hero:
            self.spent_items.append(w.item)
        if not roll["ok"]:
            self.say(f"{by.name} attacks {at.name} {with_} and misses{blows.missed(roll, at, w.ranged, saved_by, min(target, BASE))}", by, roll)
            if w.energy and roll["total"] <= target - 10:
                self.say(f"{by.name} loses control of the blade", by)
                self.hurt(by, w.damage // 2, "their own blade")
            elif w.ranged and at.has("deflect-bolts") and roll["total"] <= target - 5:
                self.say(f"{at.name} sends the bolt back", at)
                self.hurt(by, w.damage, "their own bolt", source=at)
            return roll
        self.say(f"{by.name} hits {at.name} {with_}", by, roll)
        self.hurt(at, self.damage_of(by, w, at), w.name, source=by, stun=w.stun, ion=w.ion, ranged=w.ranged)
        if w.wide:
            beside = [b for b in self.bodies if b.side == at.side and b is not at and b.up][:3]
            for b in beside:
                self.hurt(b, w.wide, w.name, source=by, stun=w.stun)
        return roll

    def damage_of(self, by: Body, w: Weapon, at: Body) -> int:
        muscle = by.strength_damage * (2 if by.fate else 1) if w.strength else 0
        big = max(0, by.scale - at.scale) // 3 * 3
        self.blow = " + ".join([f"{w.name} {code(w.damage)}", *([f"strength damage {code(muscle)}"] if muscle else []), *([f"size {code(big)}"] if big else [])])
        return w.damage + muscle + big

    def hurt(self, body: Body, damage: int, what: str, *, source: Body | None = None, stun=False, ion=False, ranged=False, resist="armor") -> int:
        """Damage against what they can take. Returns how much came through."""
        blow, self.blow = self.blow or f"{what} {code(damage)}", ""
        if not body.up or damage < 1:
            return 0
        guard = next((b for b in self.standing(body.side) if (e := b.has("guarding")) and e["who"] == body.id and b is not body), None)
        if guard:
            self.say(f"{guard.name} takes it in their place", guard)
            body = guard
        if ion and not self.machine(body):
            self.say(f"It does nothing to {body.name}", body)
            return 0
        shield = (body.armor + (body.summed("bolts") if ranged else 0)) if resist == "armor" else 0
        soak = body.total("strength") if not body.body_points or body.fate or stun else 0
        if body.fate:
            soak *= 2
        if resist == "mind":
            soak = max(soak, body.total("willpower")) + body.summed("mental")
        total = self.sum(damage)
        held = self.sum(soak + shield + 3 * (body.resist // 3)) + body.resist % 3 + (max(0, body.scale - source.scale) if source else 0)
        through = total - held
        holds = [f"Strength {code(soak)}" if resist != "mind" else f"will {code(soak)}"] if soak else []
        holds += [f"{(getattr(body, 'armored', None) or ['armor'])[0]} {code(body.worn)}"] if shield and body.worn else []
        holds += [f"{e['name']} {code(e['armor'])}" for e in body.effects if e.get("armor")] if shield else []
        holds += [f"against shots {code(n)}"] if shield and ranged and (n := body.summed("bolts")) else []
        holds += [f"natural toughness {code(body.resist)}"] if body.resist else []
        self.sums.append(f"Damage: {blow}, rolled {total}. {body.name}'s roll to withstand it: {held} ({' + '.join(holds) or 'nothing to hold it with'}).")
        if self.relaxed and body.side == "party":
            through = through - 3 if not body.body_points else (through + 1) // 2
            self.sums.append("The gentle setting makes it less.")
        if body.is_hero and "last-stand" not in body.sheet.auto_off:
            for _ in range(2):
                if not (through >= body.hp if body.body_points else through >= 9 or through >= 4 and body.wound >= 3) or stun or not self.pay(body, 1):
                    break
                through -= throw(self.tape, 0, 1)["total"]
                self.sums.append(f"After the Character Point {max(0, through)} is left.")
                self.say(f"{body.name} spends a Character Point to withstand it", body)
        self.sums.append(f"{through} above what was held gets through." if through > 0 else "Nothing gets through.")
        if through <= 0:
            numbers = f" ({total} damage against {held})" if total <= held else ""  # for the player; the narrator never sees them
            self.say(self.what_held(body, what, shield, resist, stun, source) + numbers, body, held=True)
            return 0
        before = body.wound
        if shield and body.worn and not stun:
            self.say(f"It gets through {self.armor_of(body)}", body)
        if body.body_points:
            self.lose(body, through, stun)
        else:
            self.wound(body, through, stun)
        if body.is_hero:
            self.taken += through if body.body_points else max(1, body.wound - before)
        return through

    def armor_of(self, body: Body) -> str:
        worn = getattr(body, "armored", None)
        return f"{body.name}'s {worn[0].lower() if worn else 'armor'}"

    def what_held(self, body: Body, what: str, shield: int, resist: str, stun: bool, source: Body | None) -> str:
        """Why a hit did nothing. Without a reason, a story tells of a bolt in the flesh and of somebody unhurt in the same breath."""
        if resist == "mind":
            return f"{body.name}'s will holds against it"
        if what in ("the fall", "the mishap"):
            return f"{body.name} comes away from it unhurt"
        if source and body.scale > source.scale:
            return f"It glances off {body.name}, who is too big for it"
        if shield and body.worn:
            return f"{self.armor_of(body)} stops it"
        if shield:
            return f"{body.name} is shielded, and it doesn't get through"
        if stun:
            return f"{body.name} stays on their feet, only dazed for a moment"
        return f"It only grazes {body.name}, without a wound"

    def machine(self, body: Body) -> bool:
        who = f"{body.name} {body.person.role if body.person else ''} {body.person.description if body.person and hasattr(body.person, 'description') else ''}".casefold()
        return bool(re.search(r"\b(droid|robot|machine|walker|drone|speeder|turret)s?\b", who))

    def lose(self, body: Body, points: int, stun: bool) -> None:
        if stun:
            return self.knock_out(body)
        body.hp = max(0, body.hp - points)
        self.say(f"{body.name} is hurt: {points} body points" if body.up else f"{body.name} goes down", body, damage=points, down=None if body.up else body.id, target=body.id)
        if not body.up:
            self.fall(body, 5 if body.side == "party" else 6 if points >= body.max_hp * 0.9 else 5)

    def wound(self, body: Body, through: int, stun: bool) -> None:
        level = 1 if through <= 3 else 2 if through <= 8 else 4 if through <= 12 else 5 if through <= 15 else 6
        now = body.wound
        if stun:
            return self.knock_out(body) if through >= 4 else self.stun(body)
        if level == 1 and now == 0 and not body.has("stunned") and not body.mook:
            return self.stun(body)
        if level <= max(now, 1):
            level = max(now, 1) + 1
        if body.is_hero or body.side == "party":  # one blow never kills them outright
            level = min(level, 5)
        elif body.mook:
            level = max(level, 4)
        body.noted = level
        body.hp = {2: 2, 3: 1}.get(level, 0)
        if level == 4 and body.is_hero:
            roll = self.roll(body, "Stamina", max(("stamina", "willpower"), key=body.total), 15)
            if roll["ok"]:
                body.hp = 1
                return self.say(f"{body.name} is terribly hurt and stays up by will alone", body, roll, damage=1, target=body.id)
        if body.up:
            return self.say(f"{body.name} is {WOUNDS[level]}", body, damage=1, target=body.id)
        self.say(f"{body.name} is {'killed' if level == 6 else 'mortally wounded and collapses' if level == 5 else 'out of the fight'}", body, damage=1, down=body.id, target=body.id)
        self.fall(body, level)

    def stun(self, body: Body) -> None:
        self.add(body, {"id": "stunned", "name": "Stunned", "rounds": 2, "quiet": True})
        self.say(f"{body.name} is stunned for a moment", body, target=body.id)

    def knock_out(self, body: Body) -> None:
        """Unconscious without a wound."""
        self.say(f"{body.name} is stunned and drops unconscious", body, down=body.id, target=body.id)
        body.hp = 0
        body.noted = 4

    def fall(self, body: Body, level: int) -> None:
        body.noted = level
        if level == 6 and body.person and body.side == "foes":
            body.person.alive = False

    def lie_down(self) -> None:
        """The player's character is out: they come round, hold on, or die."""
        hero, sheet = self.hero, self.hero.sheet
        sheet.dying += 1
        hero.actions = 1
        if hero.wound >= 5:
            target = 3 + 3 * sheet.dying
            roll = self.roll(hero, "Strength", "strength", target, extras=[{"name": "wounds don't count here", "value": 0}])
            self.remember(roll)
            if not roll["ok"]:
                hero.noted = 6
                return self.say(f"{hero.name} dies of the wounds", hero, roll)
            if roll["total"] >= 15 or sheet.dying >= 4:
                hero.noted, sheet.dying = 4, 0
                return self.say(f"{hero.name} stops bleeding, but doesn't wake yet", hero, roll)
            return self.say(f"{hero.name} still holds on to life", hero, roll)
        roll = self.roll(hero, "Stamina", "stamina", 10)
        self.remember(roll)
        if roll["ok"] or sheet.dying >= 3:
            hero.hp, sheet.dying = 1, 0
            hero.noted = 3
            return self.say(f"{hero.name} comes round, badly hurt", hero, roll, heal=1, target="player")
        self.say(f"{hero.name} lies unconscious", hero, roll)

    # --- healing ---

    def tend(self, by: Body, at: Body, points=0, kit=False) -> None:
        if at.hp >= at.max_hp:
            return self.say(f"{at.name} isn't wounded", by)
        extras = [] if kit or by.has("medicine") else [{"name": "without supplies", "value": -3}]
        roll = self.roll(by, self.name_of("medicine"), "medicine", 6 if at.body_points else MEDICINE[max(1, at.wound)], extras=extras, points=points)
        if by.is_hero:
            self.remember(roll)
        if not roll["ok"]:
            return self.say(f"{by.name} can't do anything for {at.name}'s wounds", by, roll)
        self.mend(at, roll["total"])
        self.say(f"{by.name} treats {at.name}'s wounds", by, roll, heal=1, target=at.id)

    def mend(self, body: Body, total: int) -> None:
        """One wound level better, or the body points a roll gives back."""
        if body.body_points:
            body.hp = min(body.max_hp, body.hp + max(1, self.sum(next((h for over, h in HEALS if total > over), 0))))
            return
        level = body.wound - 1 if body.wound != 2 else 0
        body.noted = level
        body.hp = {0: WHOLE, 2: 2, 3: 1}.get(level, 0)

    def use_item(self, key: str, targets: list[Body], points: int) -> None:
        item = self.hero.items.get(key)
        if not item:
            return self.fail(f"{self.hero.name} doesn't have that")
        name = item.name.casefold()
        if "bacta" in name:
            at = targets[0] if targets else self.hero
            self.spent_items.append(key)
            self.add(at, {"id": "bacta", "name": "Bacta", "healing": 3, "until_rest": True})
            return self.say(f"{self.hero.name} puts {item.name} on {at.name}; it helps them heal over night", self.hero)
        self.spent_items.append(key)
        self.tend(self.hero, targets[0] if targets else self.hero, points, kit=True)

    # --- the Force ---

    def power(self, by: Body, id_: str, targets: list[Body], points=0, u: dict | None = None) -> None:
        p = self.pack.powers.get(id_)
        if not p or by.total(p["skill"]) < 3:
            return self.fail(f"{by.name} can't do that")
        side = targets or ([self.hero] if by.side == "foes" else [])
        hostile = bool(p.get("resisted_by"))
        at = next((t for t in side if t is not by and t.up), None) if hostile else side[0] if side else by
        if hostile and not at:
            at = next(iter(self.standing("foes" if by.side == "party" else "party")), None)
        if id_ == "deflect-bolts" and not any(w.energy for w in by.weapons().values()):
            return self.fail(f"{by.name} needs an energy blade in hand for that")
        if hostile and at and id_ in MIND and self.machine(at):
            return self.say(f"{at.name} is a machine; there is no mind to touch", by)
        target, extras = p["difficulty"], []
        if by.is_hero and (fallen := by.sheet.fallen):
            extras = [{"name": "the dark side", "value": 3 if p["side"] == "dark" else -10 if p["side"] == "light" else 0}]
        if id_ == "push-person" and at:
            target += passive(at.total("strength"))
        roll = self.roll(by, f"{p['name']} ({self.name_of(p['skill'])})", p["skill"], target, extras=extras, points=points)
        if by.is_hero:
            self.remember(roll)
        on = f" on {at.name}" if at and at is not by else ""
        if p["side"] == "dark" and by.is_hero:
            self.mark(by)
        if not roll["ok"]:
            return self.say(f"{by.name} reaches for the Force to use {p['name']}{on}, but it doesn't answer", by, roll)
        rounds = {"2 rounds": 2, "5 rounds": 5, "10 rounds": 10}.get(p["duration"], 12)
        n, effect = pips(p["effect"]), {"id": id_, "name": p["name"], "rounds": rounds}
        if at and id_ in MIND:
            mine, theirs = self.sum(n), self.sum(at.total("willpower") + at.summed("mental"))
            won = mine >= theirs
            says = {"read-feelings": "feels what truly moves {0}", "mind-influence": "plants a thought in {0}'s mind", "dominate": "takes hold of {0}'s will"}[id_].format(at.name)
            if won and id_ == "dominate" and self.fighting:
                self.add(at, {"id": "prone", "name": "Held", "rounds": 2, "quiet": True})
            return self.say(f"{by.name} {says}" if won else f"{at.name}'s will is too strong for {by.name}", by, roll)
        if "damage" in p["effect"] and at:
            self.say(f"{by.name} strikes {at.name} with {p['name']}", by, roll)
            through = self.hurt(at, n, p["name"], source=by, resist="mind" if "willpower" in p["resisted_by"] else "armor" if "armour" in p["resisted_by"] else "none")
            if through and id_ == "drain-warmth" and by.hp < by.max_hp:
                self.mend(by, 10)
                self.say(f"{by.name} grows stronger from it", by, heal=1, target=by.id)
            return
        if id_ == "push-person" and at:
            self.add(at, {"id": "prone", "name": "Thrown down", "rounds": 2, "quiet": True})
            self.say(f"{by.name} throws {at.name} off their feet with the Force", by, roll)
            if roll["total"] >= target + 5:
                self.hurt(at, 6, "the fall", source=by)
            return
        if id_ == "heal":
            at = at or by
            if at.hp >= at.max_hp:
                return self.say(f"{at.name} isn't wounded", by, roll)
            if self.sum(n) >= (6 if at.body_points else MEDICINE[max(1, at.wound)]):
                self.mend(at, 15)
                return self.say(f"{by.name} heals {at.name} with a touch", by, roll, heal=1, target=at.id)
            return self.say(f"{by.name} lays hands on {at.name}, but the wound is too deep", by, roll)
        if "armour" in p["effect"]:
            effect[{"calm-mind": "mental", "deflect-bolts": "bolts"}.get(id_, "armor")] = n
        elif id_ == "battle-focus":
            effect["bonus"] = dict.fromkeys(COMBAT, 3)
        elif id_ == "swift-body":
            effect["attribute"] = {(u or {}).get("option") or "agility": 3}
        elif m := re.match(r"([a-z/ -]+?) (\d+D)", p["effect"]):
            if m[1] in self.pack.skills:
                effect["skill"] = {m[1]: n}
        self.add(by, effect)
        self.say(f"{by.name} uses {p['name']}" + (on if id_ not in ("far-voice",) else ""), by, roll)

    def mark(self, hero: Hero) -> None:
        """The house rule of the dark side: every mark brings the fall closer."""
        sheet = hero.sheet
        sheet.dark_marks += 1
        if not sheet.fallen and self.tape.d(6) < sheet.dark_marks:
            sheet.fallen = True
            return self.say(f"{hero.name} gives in to the dark side. Something in them has changed for good", hero, story=True)
        self.say(f"The dark side leaves its mark on {hero.name}", hero, story=True)

    # --- everyone else ---

    def pick_target(self, by: Body) -> Body | None:
        there = self.standing("party" if by.side == "foes" else "foes")
        if not there:
            return None
        if by.side == "party":
            return min(there, key=lambda b: (b.hp / b.max_hp, b.id))
        return there[self.tape.d(len(there)) - 1] if len(there) > 1 else there[0]

    def npc_acts(self, by: Body, at: Body | None = None) -> None:
        at = at or self.pick_target(by)
        way = by.best()
        if not at or not way:
            return
        guard = max(DEFENCES, key=lambda h: by.total(DEFENCES[h]))
        by.actions = 1
        if by.total(DEFENCES[guard]) >= 15:  # good enough to defend and attack in one round
            by.actions = 2
            self.defend(by, guard)
        dark = [i for i in ("lightning", "choke") if by.total(self.pack.powers[i]["skill"]) >= 3 * (self.pack.powers[i]["difficulty"] // 3)]
        if dark and by.side == "foes" and self.tape.d(6) <= 2:
            self.power(by, dark[0], [at])
        else:
            self.attack(by, way, at)
        by.actions = 1

    def powers_of(self, by: Body) -> list[dict]:
        return [{"id": f"power:{k}", "name": p["name"], "target": "enemy" if p.get("resisted_by") else "ally" if k == "heal" else ""} for k, p in self.pack.powers.items()
                if p["side"] != "dark" and k in ("heal", "push-person", "force-shield", "battle-focus", "force-burst") and by.total(p["skill"]) >= p["difficulty"] - 3]

    def member_options(self, by: Body) -> list[dict]:
        way = by.best()
        out = [{"id": "attack", "name": f"attack with {way.name}", "target": "enemy"}] if way else []
        out += [{**p, "name": f"use {p['name']}"} for p in self.powers_of(by)]
        others = [b for b in self.party if b is not by]
        if others:
            out.append({"id": "protect", "name": "stand in front of someone and take what is meant for them, with one attack of their own", "target": "ally"})
        if any(b.hp < b.max_hp for b in self.party):
            out.append({"id": "tend", "name": "treat someone's wounds", "target": "ally"})
        return [*out, {"id": "dodge", "name": "only defend themselves", "target": ""}, {"id": "fall_back", "name": "get out of reach", "target": ""}]

    def member_acts(self, by: Body, pick: dict) -> None:
        act, target = pick.get("act", ""), self.body(pick.get("target", ""))
        if pick.get("refuses"):
            self.say(f"{by.name} doesn't do what was asked" + (f": {pick['why']}" if pick.get("why") else ""), by, story=True)
        friend = target if target and target.side == "party" and target is not by else self.hero
        foe = target if target and target.side == "foes" and target.up else None
        if act.startswith("power:"):
            p = self.pack.powers.get(act[6:])
            return self.power(by, act[6:], [foe or self.pick_target(by)] if p and p.get("resisted_by") else [friend if act == "power:heal" else by])
        if act == "protect":
            self.add(by, {"id": "guarding", "name": f"Guarding {friend.name}", "who": friend.id, "rounds": 1, "quiet": True})
            self.say(f"{by.name} stands in front of {friend.name}", by)
            by.actions = 2
            if (t := foe or self.pick_target(by)) and (way := by.best()):
                self.attack(by, way, t)
            by.actions = 1
        elif act == "tend":
            self.tend(by, target if target and target.side == "party" else min(self.party, key=lambda b: b.hp / b.max_hp), kit=True)
        elif act in ("dodge", "fall_back"):
            by.defending = passive(max(by.total(s) for s in DEFENCES.values())) + 10
            self.say(f"{by.name} {'only defends' if act == 'dodge' else 'gets out of reach'}", by)
        else:
            self.npc_acts(by, foe)


def shown_effects(body: Body) -> list[dict]:
    return [{"id": e["id"], "name": e["name"], "concentration": False, "left": f"{e['rounds']} rounds" if e.get("rounds") else ""} for e in body.effects]


__all__ = ["Table", "Hero", "Npc", "code"]
