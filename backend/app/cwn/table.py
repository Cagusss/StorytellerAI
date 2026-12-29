"""One round of Cities Without Number, played out: attacks, Shock, trauma, hacking, and what everyone else does.
Two things are simpler than the book: distances aren't tracked, and whoever shoots in a fight also has cover."""
import re

from .. import blows
from ..five.dice import value
from .people import INJURIES, Body, Hero, Npc, Weapon

HACKS = ("glitch", "blind", "deactivate", "sabotage", "hijack", "stun", "kill")  # what the app works out in a fight
BLAST = 3  # how many a grenade reaches at most
LAST_ROUND = 6  # of a mortal injury
COVER = 2


class Table:
    def __init__(self, pack, hero: Hero, bodies: list[Body], tape, *, fighting=False, round_=0, first="party", relaxed=False, injuries="kind", start=0, shaken=False):
        self.pack, self.hero, self.bodies, self.tape = pack, hero, bodies, tape
        self.fighting, self.round, self.first, self.relaxed, self.injuries = fighting, round_, first, relaxed, injuries
        self.start, self.shaken = max(start, len(self.foes)), shaken  # foes at the beginning; whether their morale was tested
        self.events: list[dict] = []
        self.sums: list[str] = []
        self.main: dict | None = None
        self.initiative: dict | None = None
        self.failed = self.beaten = False
        self.taken = 0
        self.spent_items: list[str] = []
        self.picks: dict = {}

    foes = property(lambda self: [b for b in self.bodies if b.side == "foes"])
    party = property(lambda self: [b for b in self.bodies if b.side == "party"])

    def body(self, id_: str) -> Body | None:
        return next((b for b in self.bodies if b.id == id_), None)

    def standing(self, side: str) -> list[Body]:
        return [b for b in self.bodies if b.side == side and b.up]

    def say(self, text: str, body: Body, roll: dict | None = None, **more) -> None:
        more |= blows.weight(self, more)
        if self.sums:  # how it was reckoned: for the player's questions, never for the narrator
            more["sums"], self.sums = " ".join(self.sums), []
        self.events.append({"text": text, "side": body.side, **({"roll": roll} if roll else {}), **{k: v for k, v in more.items() if v not in (None, 0, "")}})

    def fail(self, text: str) -> None:
        self.failed = True
        self.say(text, self.hero)

    def remember(self, roll: dict) -> None:
        self.main = self.main or roll

    # --- dice ---

    def sum(self, formula: str) -> int:
        return max(0, value(formula, {}, lambda n, s: sum(self.tape.d(s) for _ in range(n)))) if formula else 0

    def ready(self, what: str, *, off: str = "") -> bool:
        """Something that works once in a scene ("scene:x") or a day ("day:x")."""
        return not self.hero.used.get(what) and (off or what.partition(":")[2]) not in self.hero.sheet.auto_off

    def spend(self, what: str) -> None:
        self.hero.used[what] = self.hero.used.get(what, 0) + 1

    def check(self, skill: str, target: int, *, extras=(), name="") -> dict:
        """2d6 and the skill, for the player's character."""
        hero = self.hero
        parts, count, attribute = hero.check_parts(skill)
        parts = [*parts, *(e for e in extras if e["value"])]

        def throw():
            dice = [self.tape.d(6) for _ in range(count)]
            if skill == "talk" and "diplomat" in hero.foci:
                dice = [self.tape.d(6) if d == 1 else d for d in dice]
            return sorted(dice, reverse=True)

        dice, helped = throw(), []
        total = lambda d: sum(d[:2]) + sum(p["value"] for p in parts)  # noqa: E731
        again = [("scene:ghost", "Ghost", "ghost" in hero.edges and skill == "sneak"), ("scene:driver", "Ace Driver", "ace-driver" in hero.foci and skill in ("drive", "fix")),
                 ("scene:roamer", "Roamer", hero.foci.get("roamer") == 2 and skill in ("survive", "drive")), ("scene:masterful", "Masterful Expertise", "masterful-expertise" in hero.edges and skill not in ("punch", "shoot", "stab")),
                 ("day:funes", "Funes Complex", "funes-complex" in hero.implants and attribute == "int")]
        for key, called, fits in again:
            if total(dice) < target and fits and self.ready(key):
                self.spend(key)
                other = throw()
                helped.append(called)
                dice = max(dice, other, key=total)
        if total(dice) < target and "operators-fortune" in hero.edges and self.ready("day:fortune"):
            self.spend("day:fortune")
            if self.tape.d(6) > 1:
                helped.append("Operator's Fortune")
        ok = total(dice) >= target or "Operator's Fortune" in helped
        roll = {"skill": name or self.pack.skills[skill]["name"], "dice": dice, "sum": True, "die": sum(dice[:2]), "edge": "none", "bonuses": parts, "total": total(dice), "target": target, "outcome": "success" if ok else "failure", "ok": ok}
        return roll | ({"helped": helped} if helped else {})

    def save(self, body: Body, kind: str, change=0) -> dict:
        die, target = self.tape.d(20), body.save(kind)
        ok = die == 20 or die > 1 and die + change >= target
        return {"skill": f"{kind.capitalize()} save", "dice": [die], "die": die, "edge": "none", "bonuses": [{"name": "circumstances", "value": change}] if change else [], "total": die + change, "target": target, "outcome": "success" if ok else "failure", "ok": ok}

    # --- the round ---

    def run(self, uses: list[dict]) -> None:
        hero, was_down = self.hero, not self.hero.up
        ambush = not self.round and self.fighting and any("execute" in u.get("riders", []) for u in uses)
        if self.fighting and not self.round:
            self.round = 1
            if ambush:
                self.first = "party"
            else:
                self.roll_initiative()
        for b in self.bodies:
            b.shielded = getattr(b, "guarded", False)
        if self.fighting and self.first == "foes":
            self.side_acts("foes")
        self.hero_acts(uses)
        if self.fighting and self.standing("foes"):
            self.side_acts("party")
        if self.fighting:
            self.waver()
        if self.fighting and self.first != "foes":
            self.side_acts("foes")
        for b in self.bodies:
            b.defending = b.charging = False
        self.pass_round()
        if self.fighting and was_down and hero.sheet.dying and not hero.has("stable"):  # another full round has gone by
            hero.sheet.dying += 1
            if hero.sheet.dying > LAST_ROUND:
                self.say(f"{hero.name} bleeds to death", hero)
        if self.fighting and not self.standing("foes"):
            self.finish_fight()
        if self.fighting and not self.standing("party"):
            self.beaten = True
        elif self.fighting:
            self.round += 1
        elif not hero.up and any(not b.is_hero for b in self.standing("party")):
            self.bring_round()

    def roll_initiative(self) -> None:
        hero = self.hero
        if not self.foes:
            return
        sure = hero.foci.get("alert") == 2 or "reaction-booster-ii" in hero.implants
        more = hero.mod("dex") + 2 * ("reaction-booster-i" in hero.implants)
        mine, theirs = self.tape.d(8), self.tape.d(8)
        if "alert" in hero.foci:
            mine = max(mine, self.tape.d(8))
        first = sure or mine + more >= theirs
        self.first = "party" if first else "foes"
        self.initiative = {"player": mine + more, "enemy": theirs, "first": "player" if first else "enemy"}
        self.say(f"{hero.name} is quicker" if first else f"{self.foes[0].name} is quicker", hero if first else self.foes[0])

    def side_acts(self, side: str) -> None:
        for b in list(self.bodies):
            if b.side != side or b.is_hero or not b.up or not self.standing("party" if side == "foes" else "foes"):
                continue
            if e := b.has("frozen"):
                b.effects.remove(e)
                self.say(f"{b.name} can't do anything: {e['name'].lower()}", b)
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

    def add(self, body: Body, effect: dict) -> None:
        body.effects[:] = [e for e in body.effects if e["id"] != effect["id"]]
        body.effects.append(effect)

    def waver(self) -> None:
        """Those who have lost half of their number may run."""
        left = self.standing("foes")
        if self.shaken or not left or 2 * len(left) > self.start or self.start < 2:
            return
        self.shaken = True
        if all(isinstance(b, Npc) and b.machine for b in left):
            return
        if self.tape.d(6) + self.tape.d(6) > max(b.block.get("morale", 8) for b in left):
            self.say(f"{' and '.join(b.name for b in left)} {'lose' if len(left) > 1 else 'loses'} heart and {'run' if len(left) > 1 else 'runs'}", left[0], story=True)
            for b in left:
                b.side = "gone"
            self.finish_fight()

    def finish_fight(self) -> None:
        self.fighting, self.round = False, 0
        for b in self.bodies:
            b.effects[:] = [e for e in b.effects if e.get("rounds") is None and not e.get("fight")]
            for k in [k for k in b.used if k.startswith(("fight:", "scene:"))]:
                del b.used[k]

    # --- the player ---

    def hero_acts(self, uses: list[dict]) -> None:
        hero = self.hero
        if not hero.up:
            return self.lie_down()
        if hero.sheet.dying:
            hero.sheet.dying = 0
        if e := hero.has("frozen"):
            hero.effects.remove(e)
            return self.say(f"{hero.name} can't do anything this round", hero)
        plan: list[dict] = []
        for u in uses:
            plan += [u] * max(1, min(3, int(u.get("times") or 1)))
        if any(u["id"] == "basic:defend" for u in plan):
            plan = [next(u for u in plan if u["id"] == "basic:defend"), *(u for u in plan if not self.takes_main(u))]
        mains, hacked, late = 1, "hacker" not in hero.edges, []
        for u in plan:
            if not hero.up:
                return
            if self.fighting and self.takes_main(u):
                hack = u["id"].startswith("ability:hack:")
                if hack and not hacked:
                    hacked = True
                elif mains:
                    mains -= 1
                elif not hack and (more := self.quicker()):
                    self.spend("scene:reflexes")
                    self.say(f"{hero.name}'s {more} kick in", hero)
                else:
                    late.append(u)
                    continue
            self.use(u)
        if late:
            self.say("There is no time for more in this round", hero)

    def takes_main(self, u: dict) -> bool:
        return u["id"] not in ("ability:dazzle", "ability:shock-fists", "ability:shrapnel", "ability:whirlwind", "basic:move") and not (u["id"].startswith("item:") and self.quick_item(u["id"][5:]))

    def quick_item(self, key: str) -> bool:
        return self.hero.rules.get(key, {}).get("kind") == "Drug" and "lurch" not in self.hero.items[key].name.casefold()

    def quicker(self) -> str:
        """Enhanced reflexes that still have an action to give in this scene."""
        used = self.hero.used.get("scene:reflexes", 0)
        if "failing implants" in self.hero.hurts:
            return ""
        return "enhanced reflexes" if "enhanced-reflexes-iii" in self.hero.implants and used < 2 or not used and any(i.startswith("enhanced-reflexes") for i in self.hero.implants) else ""

    def use(self, u: dict) -> None:
        kind, _, what = u["id"].partition(":")
        targets = [b for t in u.get("targets", []) if (b := self.body(t))]
        riders = u.get("riders", [])
        hero = self.hero
        if kind == "check":
            return self.hero_check(u)
        if kind == "attack":
            return self.hero_attack(what, targets, riders)
        if kind == "item":
            return self.use_item(what, targets)
        if what.startswith("hack:"):
            return self.hack(what[5:], targets, str(u.get("option") or ""))
        if what == "defend":
            hero.defending = True
            return self.say(f"{hero.name} takes cover and does nothing but stay alive", hero)
        if what == "move":
            return self.say(f"{hero.name} moves", hero)
        if what == "first-aid":
            return self.first_aid(targets[0] if targets else hero)
        if what in ("dazzle", "shock-fists", "shrapnel"):
            if hero.room < 1 or "failing implants" in hero.hurts:
                return self.fail(f"{hero.name}'s body can't take the strain of it")
            hero.sheet.strain += 1
            if what == "shock-fists":
                self.add(hero, {"id": "shock-fists", "name": "Shock fists", "fight": True})
                return self.say(f"{hero.name}'s fists crackle with current", hero)
            self.spend(f"scene:{what}")
            there = self.standing("foes")[:5]
            self.say(f"{hero.name} {'fires a strobe of blinding light' if what == 'dazzle' else 'sends a cloud of shrapnel in all directions'}", hero)
            for b in there:
                if what == "shrapnel":
                    self.blast(hero, b, "2d6", "the shrapnel", trauma=("1d8", 2))
                elif not self.save(b, "physical")["ok"]:
                    self.add(b, {"id": "dazzled", "name": "Dazzled", "ac": -4, "hit": -4, "rounds": self.tape.d(6)})
                    self.say(f"{b.name} is dazzled", b)
            return
        if what == "whirlwind":
            w = max((w for w in hero.weapons().values() if w.shock), key=lambda w: w.shock, default=None)
            if not w:
                return self.fail(f"{hero.name} needs a blade in hand for that")
            self.spend("scene:whirlwind")
            self.say(f"{hero.name} whirls through them with {w.name.lower()}", hero)
            for b in self.standing("foes"):
                self.shock(hero, w, b)
            return
        self.fail(f"{hero.name} can't do that")

    def hero_check(self, u: dict) -> None:
        hero, low = self.hero, u["skill"].casefold()
        skill = next((k for k, s in self.pack.skills.items() if s["name"].casefold() == low), "")
        change = {"advantage": 1, "disadvantage": -1}.get(u.get("edge", ""), 0)
        extras = [*u.get("extra", []), {"name": "better circumstances" if change > 0 else "worse circumstances", "value": change}]
        kind = next((k for k in ("physical", "evasion", "mental", "luck") if low.startswith(k)), "")
        if kind and not skill:
            roll = self.save(hero, kind, sum(e["value"] for e in extras))
        else:
            roll = self.check(skill or "exert", int(u["dc"]), extras=extras)
        self.remember(roll)
        self.say(f"{hero.name} tries {roll['skill']}: {roll['outcome']}", hero, roll)
        if not roll["ok"] and u.get("harm"):
            self.hurt(hero, self.sum(u["harm"]), "the mishap")

    def hero_attack(self, key: str, targets: list[Body], riders: list[str]) -> None:
        hero = self.hero
        w = hero.weapons().get(key)
        if not w:
            return self.fail(f"{hero.name} doesn't have that weapon in hand")
        if why := hero.hindered_by(w):
            return self.fail(f"{hero.name} can't use {w.name.lower()}: {why}")
        there = [t for t in targets if t.up and t is not hero] or self.standing("foes")[:1]
        if not there:
            return self.fail(f"There is nobody left to attack with {w.name.lower()}")
        extras, more = [], 0
        spare = "spare" in riders or not w.lethal
        if "burst" in riders and "burst" in w.tags:
            extras, more = [{"name": "burst", "value": 2}], 2
        if "charge" in riders and not w.ranged:
            extras.append({"name": "charge", "value": 2})
            hero.charging = True
        if "execute" in riders and self.round <= 1 and not w.grenade:
            return self.execute(w, there[0], spare)
        for i, at in enumerate(there[:1]):
            self.remember(self.attack(hero, w, at, extras=extras, more=more, spare=spare))
            if self.foes and hero.foci.get("whirlwind-assault") == 2 and not at.up and not w.ranged and self.ready("fight:again"):
                self.spend("fight:again")
                if self.standing("foes"):
                    self.attack(hero, w, self.standing("foes")[0], spare=spare)

    # --- attacks ---

    def attack(self, by: Body, w: Weapon, at: Body, *, extras=(), more=0, spare=False) -> dict:
        extras = [{"name": "to hit", "value": by.to_hit(w)}, *extras]
        if w.grenade:
            return self.throw_grenade(by, w, at, extras)
        target = at.armor(w.ranged)
        if w.ranged and self.fighting and not at.charging and self.covered(at):
            extras.append({"name": "cover", "value": -2 * COVER if at.defending else -COVER})
            if by.is_hero and "gunlink" in by.implants:
                extras.append({"name": "gunlink", "value": COVER})
        cover = sum(COVER * (2 if at.defending else 1) for e in extras if e["name"] == "cover")
        helped: list[str] = []
        bonus = sum(e["value"] for e in extras)
        die, dice = self.tape.d(20), []
        dice.append(die)
        lands = lambda d: d == 20 or d > 1 and d + bonus >= target  # noqa: E731
        hit = lands(die)
        if by.is_hero and not hit:
            if w.ranged and "gunlink" in by.implants and self.ready("scene:gunlink"):
                self.spend("scene:gunlink")
                dice.append(self.tape.d(20))
                die = max(dice)
                hit = lands(die)
                helped.append("gunlink")
            if not hit and "trajectory-optimization-node" in by.implants and (not w.ranged or "gunlink" in by.implants) and self.ready("scene:node"):
                self.spend("scene:node")
                hit, helped = True, [*helped, "trajectory node"]
            if not hit and "veterans-luck" in by.edges and self.ready("scene:luck", off="luck-attack"):
                self.spend("scene:luck")
                hit, helped = True, [*helped, "Veteran's Luck"]
        roll = {"skill": w.name, "dice": dice, "die": die, "edge": "none", "bonuses": extras, "total": die + bonus, "target": target, "outcome": "success" if hit else "failure", "ok": hit} | ({"helped": helped} if helped else {})
        with_ = f"with {w.name.lower()}"
        if hit and at.is_hero and (dodge := self.escapes(at, w)):
            roll |= {"outcome": "failure", "ok": False}
            self.say(f"{by.name} would have hit {at.name} {with_}, but {dodge}", by, roll)
            return roll
        if not hit:
            self.say(f"{by.name} attacks {at.name} {with_} and misses{self.why_missed(roll, at, w, cover)}", by, roll)
            if by.is_hero and "unarmed" in w.tags and by.foci.get("unarmed-combatant") == 2:
                self.hurt(at, self.sum("1d6"), w.name, source=by, lethal=not spare)
            elif not w.ranged:
                self.shock(by, w, at)
            return roll
        thrown = self.sum(w.damage)
        amount = thrown + by.adds(w) + more
        said = f"Damage: {w.name} {w.damage} rolled {thrown}{f', {by.adds(w) + more:+d}' if by.adds(w) + more else ''} = {max(1, amount)}."
        trauma = 0
        if w.lethal and not spare and not getattr(at, "machine", False):
            trauma = self.sum(w.trauma_die) + by.trauma_extra + at.summed("open")
        cruel = trauma >= at.trauma_target and trauma > 0
        amount = max(1, amount) * (w.trauma if cruel else 1)
        if trauma:
            said += f" Trauma Die {w.trauma_die}: {trauma} against {at.trauma_target}, {f'so the damage counts {w.trauma} times: {amount}' if cruel else 'so nothing more'}."
        if self.shocks(by, w, at):
            amount = max(amount, w.shock + by.adds(w, shock=True))
        if cruel and by.is_hero:
            roll["outcome"] = "critical success"
        self.say(f"{by.name} hits {at.name} {with_}" + (", and it is a terrible wound" if cruel else ""), by, roll)
        self.sums.append(said)
        self.hurt(at, amount, w.name, source=by, cruel=cruel, lethal=not spare and w.lethal)
        return roll

    def why_missed(self, roll: dict, at: Body, w: Weapon, cover: int) -> str:
        told = {**roll, "natural": roll["die"]}
        if cover and roll["die"] > 1 and roll["total"] >= roll["target"] - cover:
            return f": it hits what {at.name} hides behind"
        if not at.is_hero:
            return blows.dodged(at, 0, told, w.ranged)
        armor = at.armor(w.ranged) - 10 - at.mod("dex")
        return blows.missed(told, at, w.ranged, [(armor, f"{at.name}'s armor turns it aside")])

    def covered(self, b: Body) -> bool:
        """Whoever shoots, or only defends, keeps behind something."""
        if b.defending:
            return True
        way = b.best()
        return bool(way and way.ranged)

    def escapes(self, hero: Hero, w: Weapon) -> str:
        if w.ranged and "iron-hand-aegis" in hero.implants and self.ready("scene:iron-hand"):
            self.spend("scene:iron-hand")
            return f"{hero.name} catches it with the Iron Hand Aegis"
        if "veterans-luck" in hero.edges and self.ready("scene:luck", off="luck-defend"):
            self.spend("scene:luck")
            return "luck has it miss by a hair"
        return ""

    def shocks(self, by: Body, w: Weapon, at: Body) -> bool:
        any_armor = by.shocking or by.is_hero and by.foci.get("armsmaster") == 2 and w.skill == "stab"
        return bool(w.shock) and (any_armor or at.armor(False) <= w.shock_ac) and not at.defending and not at.shock_free

    def shock(self, by: Body, w: Weapon, at: Body) -> None:
        if not self.shocks(by, w, at):
            return
        if at.shielded:
            at.shielded = False
            return
        self.hurt(at, max(1, w.shock + by.adds(w, shock=True)), "the press of the attack", source=by)

    def execute(self, w: Weapon, at: Body, spare: bool) -> None:
        """A blow nobody saw coming. Shots need a check; blades simply land."""
        hero = self.hero
        if w.ranged:
            roll = self.check("shoot", 6 if hero.foci.get("snipers-eye") == 2 or "assassin" in hero.foci else 8, name=f"Aimed shot, {w.name}", extras=[{"name": "sniper's eye", "value": 1}] if "snipers-eye" in hero.foci else [])
            if hero.foci.get("snipers-eye") == 2:
                roll |= {"ok": True, "outcome": "success"}
        else:
            roll = {"skill": f"From behind, {w.name}", "dice": [], "die": 0, "edge": "none", "bonuses": [], "total": 0, "target": 0, "outcome": "success", "ok": True}
        self.remember(roll)
        if not roll["ok"]:
            return self.say(f"{hero.name} strikes from ambush with {w.name.lower()} and misses {at.name}", hero, roll)
        held = self.save(at, "physical", -max(0, hero.skills.get(w.skill, 0)) - 4 * (w.ranged and hero.foci.get("snipers-eye") == 2))
        self.say(f"{hero.name} strikes {at.name} from ambush with {w.name.lower()}", hero, roll)
        if not held["ok"]:
            at.hp = 0
            self.say(f"{at.name} never saw it coming and goes down", at, held, damage=at.max_hp, down=at.id, target=at.id)
            return
        self.hurt(at, (self.sum(w.damage) + hero.adds(w)) * (1 if spare else w.trauma), w.name, source=hero, cruel=not spare, lethal=not spare)

    def throw_grenade(self, by: Body, w: Weapon, at: Body, extras: list[dict]) -> dict:
        if by.is_hero and w.item and "launcher" not in w.tags:
            self.spent_items.append(w.item)
        die = self.tape.d(20)
        bonus = sum(e["value"] for e in extras)
        ok = die == 20 or die > 1 and die + bonus >= 10
        roll = {"skill": w.name, "dice": [die], "die": die, "edge": "none", "bonuses": extras, "total": die + bonus, "target": 10, "outcome": "success" if ok else "failure", "ok": ok}
        self.say(f"{by.name} throws {w.name.lower()}" + (f" at {at.name}" if ok else ", and it bounces away"), by, roll)
        name = w.name.casefold()
        near = [at, *(b for b in self.standing(at.side) if b is not at)][:BLAST if ok else 1]
        for b in near:
            if not ok and self.tape.d(2) == 1:
                self.say(f"It goes off too far from {b.name}", b)
            elif "smoke" in name:
                self.say("Thick smoke hides everyone", by)
                break
            elif "flash" in name:
                if not self.save(b, "physical")["ok"]:
                    self.add(b, {"id": "frozen", "name": "Blinded and deafened", "rounds": 2})
                    self.add(b, {"id": "dazzled", "name": "Dazzled", "ac": -2, "hit": -2, "rounds": self.tape.d(6)})
                    self.say(f"{b.name} is blinded and deafened", b)
            else:
                self.blast(by, b, w.damage, w.name.lower(), trauma=(w.trauma_die, w.trauma) if w.lethal else None)
        return roll

    def blast(self, by: Body, at: Body, damage: str, what: str, trauma=None) -> None:
        amount = self.sum(damage)
        cruel = bool(trauma) and not getattr(at, "machine", False) and self.sum(trauma[0]) >= at.trauma_target
        amount = max(0, amount * (trauma[1] if cruel else 1) - max(0, at.melee_ac - 14))
        if self.save(at, "evasion" if trauma else "physical")["ok"]:
            amount = (amount + 1) // 2
        if amount:
            self.hurt(at, amount, what, source=by, cruel=cruel, lethal=bool(trauma))
        else:
            self.say(f"{at.name} gets away unhurt", at)

    def hurt(self, body: Body, amount: int, what: str, *, source: Body | None = None, cruel=False, lethal=True) -> int:
        """Damage against armor and hit points. Returns how much came through."""
        if not body.up or amount < 1:
            return 0
        by = f" by {what}" if what.startswith("the ") else ""  # weapons were named with the hit
        guard = next((b for b in self.standing(body.side) if (e := b.has("guarding")) and e["who"] == body.id and b is not body), None)
        if guard:
            self.say(f"{guard.name} takes it in their place", guard)
            body = guard
        self.sums.append(f"{amount} damage from {what if what.startswith('the ') else what.lower()} to {body.name}.")
        if self.relaxed and body.side == "party":
            amount = (amount + 1) // 2
            self.sums.append(f"The gentle setting halves it to {amount}.")
        if cruel:
            body.used["fight:trauma"] = 1
        kept = min(body.soak, amount) if self.fighting else 0
        if kept:
            body.used["fight:soak"] = body.used.get("fight:soak", 0) + kept
            amount -= kept
            self.sums.append(f"Armor takes {kept} of it, {f'{amount} goes through' if amount else 'nothing goes through'}.")
        if body.temp_hp and amount:
            numb = min(body.temp_hp, amount)
            body.temp_hp -= numb
            amount -= numb
        if amount < 1:
            self.say(f"{body.name}'s armor takes all of {what if by else 'it'}" if kept else f"{body.name} is too numbed to be hurt by {what if by else 'it'}", body, held=True)
            return 0
        if body.is_hero and amount >= body.hp and "operators-fortune" in body.edges and self.ready("day:fortune"):
            self.spend("day:fortune")
            if self.tape.d(6) > 1:
                self.say(f"By sheer fortune it doesn't touch {body.name} after all", body)
                return 0
        body.hp = max(0, body.hp - amount)
        self.sums.append(f"{body.name} has {body.hp} of {body.max_hp} hit points left.")
        if body.is_hero:
            self.taken += amount
        self.say(f"{body.name} is hurt for {amount}{by}{', through the armor' if kept else ''}" if body.up else f"{body.name} goes down", body, damage=amount, down=None if body.up else body.id, target=body.id)
        if not body.up and body.is_hero:
            self.fall(body, lethal, cruel)
        return amount

    # --- falling and getting up ---

    def fall(self, hero: Hero, lethal: bool, cruel: bool) -> None:
        sheet = hero.sheet
        if not lethal:
            sheet.dying = 0
            self.add(hero, {"id": "stable", "name": "Knocked out"})
            return
        sheet.dying = 1
        if sheet.frail and self.injuries == "book":
            sheet.dying = LAST_ROUND + 1
            return self.say(f"{hero.name} was too frail for another wound like this, and dies", hero)
        if "emergency-stabilization-factor" in hero.implants and hero.room >= 1:
            sheet.strain += 1
            sheet.dying = 0
            self.add(hero, {"id": "stable", "name": "Stabilized"})
            self.say(f"The implants keep {hero.name} from bleeding out", hero)
        if hero.used.get("fight:trauma") or cruel:
            self.injure(hero)

    def injure(self, hero: Hero) -> None:
        if self.injuries == "off" or hero.no_injury:
            return
        roll = self.save(hero, "physical")
        if roll["ok"]:
            return self.say(f"{hero.name} is badly hurt, but nothing is damaged for good", hero, roll)
        spare = next((k for i, k in hero.implants.items() if i == "redundant-systems"), None)
        if spare and "redundant" not in hero.sheet.auto_off:
            hero.items[spare].equipped = False
            return self.say(f"{hero.name}'s redundant systems burn out in place of a lasting injury", hero, roll)
        n = max(1, min(12, self.tape.d(12) - bool(hero.has("avalanche"))))
        if n == 1:
            if self.injuries == "book":
                hero.sheet.dying = LAST_ROUND + 1
                return self.say(f"The wound kills {hero.name} at once", hero, roll)
            n = 2
        if n == 3 and "skull-citadel" in hero.implants or n == 10 and not hero.implants or n > 10:
            return self.say(f"{hero.name} is badly hurt, but it is only flesh", hero, roll)
        name, _ = INJURIES[n]
        if name not in hero.sheet.conditions:
            hero.sheet.conditions.append(name)
        self.say(f"{hero.name} is marked for life: {name.lower()}", hero, roll)

    def lie_down(self) -> None:
        """The player's character is out: they are kept alive, come round, or die."""
        hero, sheet = self.hero, self.hero.sheet
        if self.fighting:
            return self.say(f"{hero.name} is dying" if sheet.dying and not hero.has("stable") else f"{hero.name} lies unconscious", hero)
        if not sheet.dying or hero.has("stable"):
            return self.wake()
        roll = self.save(hero, "physical")
        self.remember(roll)
        if roll["ok"]:
            self.say(f"{hero.name} stops bleeding", hero, roll)
            return self.wake()
        sheet.dying += 2
        self.say(f"{hero.name} still bleeds" if sheet.dying <= LAST_ROUND else f"{hero.name} dies of the wounds", hero, roll)

    def wake(self) -> None:
        hero, sheet = self.hero, self.hero.sheet
        lethal = bool(sheet.dying) or any(e["id"] == "stable" and e["name"] == "Stabilized" for e in hero.effects)
        hero.effects[:] = [e for e in hero.effects if e["id"] != "stable"]
        sheet.dying, hero.hp = 0, 1
        sheet.frail = sheet.frail or lethal
        self.say(f"{hero.name} comes round" + (", frail and badly hurt" if lethal else " with an aching head"), hero, heal=1, target="player")

    def stabilize(self, by: Body) -> bool:
        """Someone tries to stop the bleeding of the player's character."""
        hero, sheet = self.hero, self.hero.sheet
        patch = next((k for k, i in hero.items.items() if "trauma patch" in i.name.casefold() and self.spent_items.count(k) < i.count), None)
        target = (6 if patch else 8) + max(0, sheet.dying - 1)
        if patch:
            self.spent_items.append(patch)
        a, b = self.tape.d(6), self.tape.d(6)
        good = self.medic(by)
        kit = patch or any("medkit" in i.name.casefold() or "med kit" in i.name.casefold() for i in [*hero.items.values(), *(by.person.inventory.values() if by.person else [])])
        parts = [p for p in ({"name": "skill", "value": good}, {"name": "without a medkit", "value": 0 if kit else -2}) if p["value"]]
        total = a + b + sum(p["value"] for p in parts)
        roll = {"skill": "Heal", "dice": [a, b], "sum": True, "die": a + b, "edge": "none", "bonuses": parts, "total": total, "target": target, "outcome": "success" if total >= target else "failure", "ok": total >= target}
        if roll["ok"]:
            self.add(hero, {"id": "stable", "name": "Stabilized"})
        self.say(f"{by.name} {'stops the bleeding' if roll['ok'] else 'fights to stop the bleeding'} of {hero.name}", by, roll)
        return roll["ok"]

    def medic(self, b: Body) -> int:
        return max(2, b.block["skill"]) if re.search(r"\bdoc|medic|nurse|surgeon|heal", b.about) else 0

    def bring_round(self) -> None:
        """The fight is over and friends are still standing: they have as many tries as there is time."""
        hero, sheet = self.hero, self.hero.sheet
        medic = max((b for b in self.standing("party") if not b.is_hero), key=self.medic)
        while sheet.dying and sheet.dying <= LAST_ROUND and not hero.has("stable"):
            if not self.stabilize(medic):
                sheet.dying += 1
        if sheet.dying > LAST_ROUND:
            return self.say(f"{hero.name} dies of the wounds", hero)
        self.wake()

    # --- healing ---

    def first_aid(self, at: Body, *, medicine="", quiet=False) -> int:
        """A minute with a medkit, or a dose of medicine. Each takes something out of the body."""
        hero = self.hero
        if self.fighting and not medicine:
            self.fail("First aid takes a minute, and there is a fight going on")
            return 0
        if at.hp >= at.max_hp:
            if not quiet:
                self.say(f"{at.name} isn't wounded", hero)
            return 0
        strained = at.used.get("strain", 0) if not at.is_hero else 0
        if at.is_hero and at.room < 1 or not at.is_hero and strained >= 10:
            if not quiet:
                self.fail(f"{at.name}'s body can't take any more medicine before it has rested")
            return 0
        if not at.up:
            at.hp = 0
        skill = hero.skills.get("heal", -1)
        got = max(1, self.sum("1d10" if medicine == "lurch" else "1d6") + skill + 2 * ("medical-support-readout" in getattr(at, "implants", {})))
        if medicine == "panacea":
            got = max(6, 2 * got)
        if medicine and hero.foci.get("healer") == 2:
            got *= 2
        got = min(got, at.max_hp - at.hp)
        at.hp += got
        if not at.is_hero:
            at.used["strain"] = strained + 1
        elif "recovery-support-unit" in at.implants and at.used.get("filter", 0) < 4:
            at.used["filter"] = at.used.get("filter", 0) + 1
        else:
            at.sheet.strain += 1
        if not quiet:
            self.say(f"{hero.name} {'gives ' + at.name + ' ' + medicine if medicine else 'patches ' + ('themselves' if at.is_hero else at.name) + ' up'}: {got} hit points", hero, heal=got, target=at.id)
        return got

    def use_item(self, key: str, targets: list[Body]) -> None:
        hero, item = self.hero, self.hero.items.get(key)
        if not item:
            return self.fail(f"{hero.name} doesn't have that")
        name, at = item.name.casefold(), targets[0] if targets else hero
        if "medkit" in name or "med kit" in name:
            self.first_aid(at)
            return
        if "lurch" in name or "panacea" in name:
            if self.first_aid(at, medicine="lurch" if "lurch" in name else "panacea"):
                self.spent_items.append(key)
            return
        if at.is_hero and hero.room < hero.rules[key].get("strain", 0):
            return self.fail(f"{hero.name}'s body can't take the strain of it")
        self.spent_items.append(key)
        if at.is_hero:
            hero.sheet.strain += int(hero.rules[key].get("strain") or 0)
        if "avalanche" in name:
            at.temp_hp = max(at.temp_hp, 10)
            self.add(at, {"id": "avalanche", "name": "Avalanche", "until": 60})
        elif "olympus" in name:
            self.add(at, {"id": "olympus", "name": "Olympus", "hit": 2, "until": 15})
        elif "boneshaker" in name:
            self.add(at, {"id": "boneshaker", "name": "Boneshaker", "hit": 2, "damage": 2, "open": 2, "until": 15})
        self.say(f"{hero.name} {'takes' if at is hero else 'gives ' + at.name} {item.name}", hero)

    # --- hacking ---

    def access(self) -> tuple[int, int]:
        """(left, at most)"""
        deck = max((r.get("access") or 0 for r in self.hero.rules.values() if r.get("kind") == "Deck"), default=0)
        most = max(0, self.hero.mod("int") + self.hero.skills.get("program", -1) + deck)
        return max(0, most - self.hero.used.get("day:access", 0)), most

    def programs(self) -> list[str]:
        own = self.hero.build.programs if self.hero.build else []
        carried = [self.pack.find_program(i.name, i.ref) for i in self.hero.items.values()]
        return list(dict.fromkeys([*own, *(c for c in carried if c)]))

    def hack(self, verb: str, targets: list[Body], subject: str) -> None:
        hero, v = self.hero, self.pack.items.get(verb)
        have = self.programs()
        if not v or verb not in have or not any(r.get("kind") == "Deck" for r in hero.rules.values()):
            return self.fail(f"{hero.name} has no program for that")
        cost = v.get("access_cost") or 0
        if cost > self.access()[0]:
            return self.fail(f"{hero.name} has no Access left for {v['name']}")
        at = next((t for t in targets if t.up and not t.is_hero), None) or (self.standing("foes")[0] if self.fighting and verb in HACKS and self.standing("foes") else None)
        subjects = [s for s in have if self.pack.items[s]["kind"] == "Subject" and self.pack.items[s]["subject"] in v["targets"]]
        if at:
            kind = "avatar" if v["targets"] == ["avatar"] else "device" if at.machine else "cyber"
            if kind not in {self.pack.items[s]["subject"] for s in subjects}:
                return self.fail(f"{hero.name} has no program that fits {at.name}")
            if kind == "avatar" and not at.online or kind == "cyber" and not at.wired:
                return self.fail(f"There is nothing in {at.name} that {v['name']} could get hold of")
            target, where = 7 + -(-at.level // 3), f"{at.name}"
        else:
            subject = subject if subject in subjects else next(iter(subjects), "")
            if not subject:
                return self.fail(f"{hero.name} has no program that fits")
            target, where = 8, f"the {self.pack.items[subject]['name'].lower()}"
        hero.used["day:access"] = hero.used.get("day:access", 0) + cost
        extras = [{"name": v["name"], "value": v.get("mod") or 0}, {"name": "wireless", "value": -2 if at else 0}, {"name": "VR crown", "value": 0 if "cranial-jack" in hero.implants else -1}]
        roll = self.check("program", target, extras=extras, name=f"{v['name']} ({'Program'})")
        self.remember(roll)
        if not roll["ok"]:
            return self.say(f"{hero.name} runs {v['name']} on {where}, but the defenses hold", hero, roll)
        self.say(f"{hero.name} runs {v['name']} on {where}, and it works", hero, roll)
        if not at:
            return
        rank = max(0, hero.skills.get("program", 0))
        if verb in ("stun", "kill"):
            cruel = verb == "kill" and self.sum("1d8") >= 6
            self.hurt(at, self.sum(f"{max(1, rank)}d10") * (3 if cruel else 1), "the feedback", source=hero, cruel=cruel, lethal=verb == "kill")
        elif verb == "hijack":
            others = [b for b in self.standing("foes") if b is not at]
            if others and (way := at.best()):
                self.attack(at, way, others[0])
            self.stop(at, "obeys someone else now")
        elif verb in ("sabotage", "deactivate") and at.machine:
            self.stop(at, "falls apart" if verb == "sabotage" else "goes dark")
        elif verb == "sabotage":
            failed = sum(not self.save(at, "physical")["ok"] for _ in range(2))
            if failed:
                self.add(at, {"id": "frozen", "name": "Implants locked up", "rounds": 2})
            if failed == 2:
                self.add(at, {"id": "sabotaged", "name": "Broken implants", "hit": -4, "fight": True})
            self.say(f"{at.name}'s implants {('hold', 'lock up', 'burn out')[failed]}", at)
        elif verb == "blind":
            self.add(at, {"id": "dazzled", "name": "Blinded", "ac": -4, "hit": -4, "rounds": rank + 2})
            self.say(f"{at.name} sees nothing any more", at)
        elif verb in ("glitch", "deactivate"):
            self.add(at, {"id": "frozen", "name": "Implants locked up" if not at.machine else "Switched off", "rounds": 2})
            self.say(f"{at.name} locks up", at)

    def stop(self, at: Body, how: str) -> None:
        at.hp = 0
        self.say(f"{at.name} {how}", at, down=at.id, target=at.id)

    # --- everyone else ---

    def pick_target(self, by: Body) -> Body | None:
        there = self.standing("party" if by.side == "foes" else "foes")
        if not there:
            return None
        if by.side == "party":
            return min(there, key=lambda b: (b.hp / b.max_hp, b.id))
        return there[self.tape.d(len(there)) - 1] if len(there) > 1 else there[0]

    def npc_acts(self, by: Body, at: Body | None = None) -> None:
        if by.side == "party" and self.hero.sheet.dying and not self.hero.up and not self.hero.has("stable"):
            self.stabilize(by)
            return
        at, way = at or self.pick_target(by), by.best()
        if at and way:
            self.attack(by, way, at)

    def member_options(self, by: Body) -> list[dict]:
        way = by.best()
        out = [{"id": "attack", "name": f"attack with {way.name}", "target": "enemy"}] if way else []
        if [b for b in self.party if b is not by]:
            out.append({"id": "protect", "name": "stand in front of someone and take what is meant for them, with an attack of their own", "target": "ally"})
        return [*out, {"id": "dodge", "name": "take cover and only defend themselves", "target": ""}, {"id": "fall_back", "name": "get out of reach", "target": ""}]

    def member_acts(self, by: Body, pick: dict) -> None:
        act, target = pick.get("act", ""), self.body(pick.get("target", ""))
        if pick.get("refuses"):
            self.say(f"{by.name} doesn't do what was asked" + (f": {pick['why']}" if pick.get("why") else ""), by, story=True)
        friend = target if target and target.side == "party" and target is not by else self.hero
        foe = target if target and target.side == "foes" and target.up else None
        if act == "protect" and friend.up:
            self.add(by, {"id": "guarding", "name": f"Guarding {friend.name}", "who": friend.id, "rounds": 1})
            self.say(f"{by.name} stands in front of {friend.name}", by)
            if (t := foe or self.pick_target(by)) and (way := by.best()):
                self.attack(by, way, t)
        elif act in ("dodge", "fall_back"):
            by.defending = True
            self.say(f"{by.name} {'takes cover' if act == 'dodge' else 'gets out of reach'}", by)
        else:
            self.npc_acts(by, foe)


def shown_effects(body: Body) -> list[dict]:
    return [{"id": e["id"], "name": e["name"], "concentration": False, "left": f"{e['rounds']} rounds" if e.get("rounds") else ""} for e in body.effects]
