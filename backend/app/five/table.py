"""One round at the table: the character does what was asked, companions help, enemies answer. Code decides everything here.

There is no map. Everyone in the fight can reach everyone else; distances, pushes and speeds are told to the narrator.
"""
from .. import blows
from .bodies import CONDITIONS, HELPLESS, Body, Creature, Hero, Weapon
from .build import SHORT
from .dice import Tape, most, value
from .ops import Cant, Ops
from .pack import Pack
from .things import Things

def aslist(x):
    return x if isinstance(x, list) else [x]


class Table(Ops, Things):
    def __init__(self, pack: Pack, hero: Hero, bodies: list[Body], tape: Tape, *, fighting=False, round_=0, first="party", now=0, dark=False, relaxed=False):
        self.pack, self.hero, self.bodies, self.tape = pack, hero, bodies, tape
        self.fighting, self.round, self.first, self.now, self.dark, self.relaxed = fighting, round_, first, now, dark, relaxed
        self.events: list[dict] = []
        self.sums: list[str] = []
        self.main: dict | None = None  # the hero's first roll, for the short summary
        self.reacted: set[str] = set()
        self.had_turn: set[str] = set()  # in this round
        self.held = ""  # why the last damage came to nothing
        self.marks: set[str] = set()  # what was already used this turn
        self.round_marks: set[str] = set()
        self.active: Body = hero
        self.eco: dict[str, int] = {}
        self.taken = 0  # damage to the hero
        self.xp = 0
        self.items: list[dict] = []  # things made, such as goodberries
        self.spent_items: list[str] = []
        self.faded: list[str] = []  # things that are no longer magical
        self.used_before = dict(hero.sheet.used)
        self.xp_from: list[str] = []
        self.failed = False
        self.dodging: set[str] = set()
        self.picks: dict[str, dict] = {}  # what each party member does: {act, target, refuses}

    # --- telling ---

    def say(self, text: str, who: Body | None = None, roll: dict | None = None, **more) -> None:
        more |= blows.weight(self, more)
        if self.sums:  # how it was reckoned: for the player's questions, never for the narrator
            more["sums"], self.sums = " ".join(self.sums), []
        self.events.append({k: v for k, v in {"text": text, "who": who.id if who else "", "side": who.side if who else "", "roll": roll, **more}.items() if v not in ("", None)})

    # --- who is who ---

    def alive(self, side: str) -> list[Body]:
        return [b for b in self.bodies if b.side == side and b.hp > 0 and not b.has("gone")]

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

    # --- when does something count? ---

    def test(self, when: str, body: Body, ctx: dict) -> bool:
        other: Body | None = ctx.get("other")
        kind, _, rest = when.partition(":")
        if isinstance(body, Hero) and (worn := body.worn(when)) is not None:
            return worn
        match kind:
            case "able":
                return body.able
            case "bloodied":
                return body.bloodied
            case "dark":
                return self.dark
            case "effect":
                return body.effect(rest) is not None
            case "not":
                return body.effect(rest) is None
            case "target_hurt":
                return bool(other) and other.hp < other.max_hp
            case "target":
                return bool(other) and (any(e["id"] == rest and e.get("by") == body.id for e in other.effects) or (rest in CONDITIONS and rest in other.conditions))
            case "sneak":
                friend = any(b is not body and b.able for b in self.alive(body.side))
                return ctx.get("net", 0) > 0 or (friend and ctx.get("net", 0) == 0)
            case "pact_weapon":
                return bool(ctx.get("attack")) and ctx["attack"].pact
            case "unarmored" | "no_shield" | "no_heavy":
                return True
        return False

    def fits(self, m: dict, body: Body, ctx: dict) -> bool:
        """Does this modifier of `body` apply to what is happening?"""
        attack: Weapon | None = ctx.get("attack")
        spell: dict | None = ctx.get("spell")
        e = m.get("_effect") or {}
        if "on" in m and ctx.get("on") not in aslist(m["on"]):
            return False
        if "ability" in m and m["k"] in ("adv", "dis", "bonus", "damage", "floor_total", "floor_die") and ctx.get("ability") not in m["ability"]:
            return False
        if m.get("ability_choice") and ctx.get("ability") != e.get("ability"):
            return False
        if "skill" in m and ctx.get("skill") not in m["skill"]:
            return False
        if "weapon" in m and not (attack and attack.is_a(m["weapon"])):
            return False
        if m.get("spell") and not spell:
            return False
        if m.get("cantrip") and not (spell and spell["level"] == 0):
            return False
        if "school" in m and not (spell and spell["school"] == m["school"]):
            return False
        if "spells" in m and not (spell and ctx.get("spell_id") in m["spells"]):
            return False
        if "_choice" in m and ctx.get("spell_id") not in m["_choice"]:
            return False
        if "_dtype_choice" in m and ctx.get("dtype") not in m["_dtype_choice"]:
            return False
        if "vs" in m and not set(m["vs"]) & set(ctx.get("vs", ())):
            return False
        if "by_type" in m and not (ctx.get("other") and ctx["other"].kind in m["by_type"]):
            return False
        if m.get("proficient") and not ctx.get("proficient"):
            return False
        if m.get("_item") and not (attack and attack.item == m["_item"]):
            return False
        if m.get("_not_item") and attack and attack.item == m["_not_item"]:
            return False
        if m.get("mine") and not (ctx.get("other") and e.get("by") == ctx["other"].id):
            return False
        if m.get("only_me") and not (ctx.get("other") and e.get("by") == ctx["other"].id):
            return False
        if m.get("not_me") and ctx.get("other") and e.get("by") == ctx["other"].id:
            return False
        if m.get("crit20") and ctx.get("die") != 20:
            return False
        if m.get("unless") and body.has(m["unless"]):
            return False
        return all(self.test(w, body, ctx) for w in m.get("when", []))

    def mods(self, body: Body, kind: str, ctx: dict):
        """Modifiers that count now, with those from the auras of whoever stands with them."""
        for m in body.mods(kind):
            if self.fits(m, body, ctx):
                yield m
        for friend in self.bodies:
            if friend.side == body.side and friend.able:
                for aura in friend.mods("aura"):
                    for m in aura["mods"]:
                        if m["k"] == kind and self.fits(m, body, ctx):
                            yield {**m, "_env": friend.env(), "_from": m.get("name") or aura.get("_from", "Aura")}

    def once(self, body: Body, m: dict) -> None:
        """This modifier is used up by counting once."""
        if m.get("once") and (e := m.get("_effect")) in body.effects:
            body.effects.remove(e)

    def immune_to(self, body: Body) -> set[str]:
        return body.immune_to() | {n for m in self.mods(body, "immune_condition", {}) for n in m["names"]}

    # --- dice ---

    def throw(self, formula, env: dict, log: list | None = None, *, crit=False, low=0, best=False, top=False) -> int:
        """Rolls a formula. `low`: dice below this count as this. `top`: every die shows its highest."""

        def dice(n, sides):
            def one():
                rolled = [max(low, sides if top else self.tape.d(sides)) for _ in range(n * (2 if crit else 1))]
                return rolled

            rolled = one()
            if best and sum(again := one()) > sum(rolled):
                rolled = again
            if log is not None:
                log.extend([sides, r] for r in rolled)
            return sum(rolled)

        return value(formula, env, dice)

    def d20(self, body: Body, on: str, ability: str, dc: int, bonuses: list[dict], label: str, *, skill="", other: Body | None = None, attack: Weapon | None = None, spell=None, spell_id="",
            vs=(), adv=(), dis=(), auto_fail=False, death=False) -> dict:
        """One d20 test with everything that touches it: advantage, bonuses, rerolls and rescues."""
        ctx = {"on": on, "ability": ability, "skill": skill, "other": other, "attack": attack, "spell": spell, "spell_id": spell_id, "vs": vs,
               "proficient": any(b["name"] in ("Proficiency", "Expertise") for b in bonuses)}
        good, bad = list(adv), list(dis)
        used = []
        for m in self.mods(body, "adv", ctx):
            good.append(m["_from"])
            used.append((body, m))
        for m in self.mods(body, "dis", ctx):
            bad.append(m["_from"])
            used.append((body, m))
        mine = body.conditions
        if on == "attack" and other:
            theirs, seen = other.conditions, body.has("sees_unseen")
            bad += [c for c in ("blinded", "frightened", "poisoned", "prone", "restrained") if c in mine]
            if "invisible" in mine or body.effect("hidden"):
                good.append("unseen")
            good += [c for c in ("blinded", "paralyzed", "petrified", "restrained", "stunned", "unconscious") if c in theirs]
            if "prone" in theirs and "unconscious" not in theirs:
                (bad if attack and attack.ranged else good).append("prone")
            if other.has("attackers_adv_dark"):  # neither sees the other, unless they see in magical darkness
                good.append("unseen in the dark")
                if not body.has("sees_dark"):
                    bad.append("darkness")
            if "invisible" in theirs and not seen and not other.has("seen"):
                bad.append("can't see them")
            if other.id in self.dodging and other.able:
                bad.append("dodging")
            other_ctx = {**ctx, "other": body}
            if not (other.has("no_attackers_adv") and other.able):
                for m in self.mods(other, "attackers_adv", other_ctx):
                    good.append(m["_from"])
                    used.append((other, m))
            elif good:
                good = []
            for m in self.mods(other, "attackers_dis", other_ctx):
                bad.append(m["_from"])
            if any(m["k"] == "dis_vs_caster" and e.get("by") == other.id for e in body.effects for m in e.get("mods", [])):
                bad.append("cursed")
        if on == "check":
            bad += [c for c in ("poisoned", "frightened") if c in mine]
        if on == "save":
            if ability == "dex" and "restrained" in mine:
                bad.append("restrained")
            if ability == "dex" and body.id in self.dodging and body.able:
                good.append("dodging")
            auto_fail = auto_fail or (ability in ("str", "dex") and bool(mine & {"paralyzed", "petrified", "stunned", "unconscious"}))
        if isinstance(body, Hero) and body.clumsy and ability in ("str", "dex"):
            bad.append(body.clumsy)
        net = (1 if good else 0) - (1 if bad else 0)
        for who, m in used:
            self.once(who, m)

        env = body.env(ability=None)
        parts = list(bonuses)
        for m in self.mods(body, "bonus", ctx):
            amount = self.throw(m["value"], m.get("_env") or env)
            parts.append({"name": m["_from"], "value": amount})
        if isinstance(body, Hero) and body.sheet.exhaustion:
            parts.append({"name": "Exhaustion", "value": -2 * body.sheet.exhaustion})
        floor = max([0, *(m["value"] for m in self.mods(body, "floor_die", ctx))])
        lucky = body.has("lucky")

        def roll_die():
            rolled = []
            for _ in range(2 if net else 1):
                d = self.tape.d(20)
                if d == 1 and lucky:
                    d = self.tape.d(20)
                rolled.append(d)
            die = max(rolled) if net >= 0 else min(rolled)
            return rolled, max(die, floor)

        dice, die = roll_die()
        flat = sum(p["value"] for p in parts)

        def works(die, flat):
            if auto_fail:
                return False
            if on in ("attack", "death"):
                if die == 1:
                    return False
                if on == "attack" and die >= ctx.get("crit", 20):
                    return True
            total = die + flat
            for m in self.mods(body, "floor_total", ctx):
                total = max(total, value(m["value"], env))
            return total >= dc

        ctx["crit"] = min([20, *(m["value"] for m in body.mods("crit"))]) if on == "attack" and (not attack or attack.is_a("any")) else 20
        notes = []
        if not auto_fail:
            for _ in range(4):
                if works(die, flat):
                    break
                got = self._rescue(body, on, ability, ctx, die, flat, dc, env, notes)
                if got is None:
                    break
                kind, amount = got
                if kind == "add":
                    parts.append({"name": notes[-1], "value": amount})
                    flat += amount
                elif kind == "set":
                    die = amount
                elif kind == "hit":
                    ctx["forced"] = True
                    break
                else:
                    if amount:
                        parts.append({"name": notes[-1], "value": amount})
                        flat += amount
                    again, new = roll_die()
                    dice, die = dice + again, (max(die, new) if kind == "better" else new)
        ok = ctx.get("forced") or works(die, flat)
        crit = on == "attack" and die >= ctx["crit"]
        outcome = ("critical success" if crit or (on == "check" and die == 20 and ok) else "success") if ok else "critical failure" if die == 1 and on in ("attack", "check") else "failure"
        edge = "advantage" if net > 0 else "disadvantage" if net < 0 else "none"
        result = {"skill": label, "dice": dice, "die": die, "edge": edge, "bonuses": parts, "total": die + flat, "target": dc, "outcome": outcome, "ok": ok, "crit": crit, "net": net}
        if auto_fail:
            result["note"] = "fails without a roll"
        if notes:
            result["helped"] = notes
        if body.is_hero and self.main is None and on in ("attack", "check"):
            self.main = result
        return result

    def _rescue(self, body: Body, on: str, ability: str, ctx: dict, die: int, flat: int, dc: int, env: dict, notes: list):
        """Something that can still turn a failed roll. Free things first; never one that couldn't help."""
        short = dc - die - flat
        natural = on == "attack" and die == 1
        ways = []
        for e in list(body.effects):
            for m in e.get("mods", []):
                if m["k"] == "rescue" and on in m["on"] and not natural and most(m["value"], {**env, **e.get("env", {})}) >= short:
                    ways.append((0, e["name"], ("effect", e, m)))
        for friend in self.bodies:
            if not isinstance(friend, Hero) or friend.side != body.side or friend.hp == 0 or not friend.able:
                continue
            for g in friend.build.grants:
                for t in g.node.get("on", []):
                    if t["on"] != "fail" or t["id"] in friend.sheet.auto_off or (friend is not body and not t.get("allies")):
                        continue
                    if on not in t["test"] or ("ability" in t and ability not in t["ability"]) or ("vs" in t and not set(t["vs"]) & set(ctx.get("vs", ()))):
                        continue
                    if t.get("cost") == "reaction" and (friend.id in self.reacted or friend.has("no_reactions")):
                        continue
                    if any(friend.build.left(p) < n for p, n in t.get("spend", {}).items()) or t["id"] in self.round_marks:
                        continue
                    if t["do"] == "add" and (natural or most(t["value"], friend.env()) < short):
                        continue
                    ways.append((1 if not t.get("spend") else 2, g.name, ("trigger", friend, t)))
        if isinstance(body, Hero) and body.sheet.inspiration and "inspiration" not in body.sheet.auto_off:
            ways.append((3, "Heroic inspiration", ("inspiration", None, None)))
        for _, name, (kind, who, t) in sorted(ways, key=lambda w: w[0]):
            if name in notes:
                continue
            notes.append(name)
            if kind == "inspiration":
                body.sheet.inspiration = False
                return "reroll", 0
            if kind == "effect":
                body.effects.remove(who)
                return "add", self.throw(t["value"], {**env, **who.get("env", {})})
            friend = who
            mine = friend.env()
            if t.get("cost") == "reaction":
                self.reacted.add(friend.id)
            if t.get("per"):
                self.round_marks.add(t["id"])
            amount = self.throw(t["value"], mine) if t["do"] == "add" else 0
            if not (t.get("refund") and amount < short):
                for p, n in t.get("spend", {}).items():
                    friend.sheet.used[p] = friend.sheet.used.get(p, 0) + n
            match t["do"]:
                case "add":
                    return "add", amount
                case "set":
                    return "set", 20
                case "hit":
                    return "hit", 0
                case _:
                    return ("better" if t.get("adv") else "reroll"), value(t["bonus"], mine) if t.get("bonus") else 0
        return None

    # --- saves and checks ---

    def dc(self, spec, body: Body | None, ctx: dict) -> int:
        """A save difficulty: a number, a formula, or "spell" for the caster's own."""
        if isinstance(spec, int):
            return spec
        if spec == "spell":
            if "dc" in ctx:
                return ctx["dc"]
            return self.spell_dc(body, ctx)
        return value(spec, body.env(ability=ctx.get("cast_ability")))

    def spell_dc(self, body: Body, ctx: dict) -> int:
        env = body.env(ability=ctx.get("cast_ability"))
        return 8 + body.pb + env["spell"] + sum(value(m["value"], env) for m in self.mods(body, "bonus", {**ctx, "on": "dc", "spell": ctx.get("spell") or {"level": 1, "school": ""}}))

    def save(self, body: Body, spec: dict, by: Body | None, ctx: dict, vs=()) -> dict:
        ability, dc = spec["ability"], self.dc(spec.get("dc", "spell"), by, ctx)
        adv = ["the fight"] if spec.get("adv_in_fight") and self.fighting else []
        dis = ["heightened"] if ctx.pop("heighten", None) else []
        fail = spec.get("fail_type") == body.kind
        spell = ctx.get("spell")
        vs = {*vs, *(["spell", f"school:{spell['school']}"] if spell else []), *([f"by:{by.kind}"] if by else []), *(["breath"] if "breath" in str(ctx.get("label", "")).casefold() else [])}
        if by and by.kind in spec.get("dis_kinds", ()) or body.kind in spec.get("dis_kinds", ()):
            dis.append("what they are")
        label = f"{SHORT[ability].capitalize()} save"
        result = self.d20(body, "save", ability, dc, body.save_mod(ability), label, other=by, vs=vs, adv=adv, dis=dis, auto_fail=fail, spell=None)
        if not result["ok"] and isinstance(body, Creature) and (top := body.info.get("legendary_resistance")) and body.stats.used.get("legendary", 0) < top:
            body.stats.used["legendary"] = body.stats.used.get("legendary", 0) + 1
            self.say(f"{body.name} shrugs it off by sheer power", body)
            result["ok"], result["outcome"] = True, "success"
        return result

    def check(self, body: Body, skill: str, dc: int, ability="", adv=(), dis=(), extra=(), label="") -> dict:
        ability, bonuses = body.check_mod(skill, ability)
        return self.d20(body, "check", ability, dc, bonuses + list(extra), label or skill or f"{SHORT[ability].capitalize()} check", skill=skill, adv=adv, dis=dis)

    # --- damage and healing ---

    def deal(self, target: Body, parts: list[list], by: Body | None, ctx: dict | None = None, crit=False, reacts=True) -> int:
        """parts: [amount, type]. Returns how much got through."""
        ctx = ctx or {}
        resist, immune = target.resist("resist"), target.resist("immune")
        weak = set(target.body.get("vulnerable", [])) if isinstance(target, Creature) else set()
        weak |= {t for m in target.mods("vulnerable") for t in m["types"]}
        pierce = {t for m in by.mods("pierce") for t in m["types"]} if by else set()
        total, self.held = 0, ""
        self.sums.append(f"Damage to {target.name}: {' + '.join(f'{max(0, int(n))} {t}' for n, t in parts) or 0}{', dice doubled by the critical hit' if crit else ''}.")
        for amount, type_ in parts:
            amount = max(0, int(amount))
            if type_ in immune:
                self.sums.append(f"Immune to {type_}.")
                self.held = f"{target.name} is immune to it"
                continue
            if type_ in resist and type_ not in pierce:
                amount //= 2
                self.sums.append(f"Resistance to {type_} halves it to {amount}.")
            if type_ in weak:
                amount *= 2
                self.sums.append(f"Vulnerable to {type_}: doubled to {amount}.")
            total += amount
        if total:
            self.held = f"{target.name} takes it without harm"
        for m in list(target.mods("resist_die")):
            if total and "resistance" not in self.marks:
                total = max(0, total - self.throw(m["value"], {}))
                self.marks.add("resistance")
        for m in list(target.mods("reduce_harm")):
            total = max(0, total - value(m["value"], target.env()))
            self.once(target, m)
        if target.is_hero and self.relaxed and total:
            total = max(1, total // 2)
            self.sums.append(f"The gentle setting halves it to {total}.")
        if not total:
            return 0
        for e in list(target.effects):
            if e["id"] == "bond" and (other := self.body(e.get("by", ""))) and other is not target:
                self.deal(other, [[total, "force"]], None, reacts=False)
        was = target.hp
        soaked = min(target.temp, total)
        target.temp -= soaked
        self._form_ends(target)
        rest = total - soaked
        if was == 0 and target.is_hero:
            target.sheet.death_failures = min(3, target.sheet.death_failures + (2 if crit else 1))
            return total
        target.hp = was - rest
        self.sums.append((f"{soaked} of it taken by temporary hit points. " if soaked else "") + f"{target.name} has {max(0, target.hp)} of {target.max_hp} hit points left.")
        if target.is_hero:
            self.taken += total
        if target.hp == 0 and was > 0:
            self._drop(target, rest - was, by)
        self._after_damage(target, total, by)
        return total

    def _form_ends(self, body: Body) -> None:
        for e in list(body.effects):
            if e.get("form") and e.get("until_temp") and body.temp == 0:
                body.effects.remove(e)
                self.say(f"{body.name} turns back into their own shape", body)

    def _after_damage(self, target: Body, total: int, by: Body | None) -> None:
        for e in list(target.effects):
            if e not in target.effects:
                continue
            if e.get("breaks") == "damage":
                self.end(target, e)
            elif e.get("on_damage") and e.get("save"):
                result = self.save(target, {**e["save"], "dc": e.get("dc", 10), "adv_in_fight": e["on_damage"] == "adv"}, None, {})
                if result["ok"]:
                    self.end(target, e)
        if target.hp > 0 and (spell := self.concentrating(target)):
            if any(spell in m["spells"] for m in target.mods("steady")):
                return
            dc = min(30, max(10, total // 2))
            adv = ["steady mind"] if any("concentration" in aslist(m["on"]) for m in target.mods("adv")) else []
            if not self.d20(target, "save", "con", dc, target.save_mod("con"), "Concentration", adv=adv)["ok"]:
                self.drop_concentration(target)

    def _drop(self, body: Body, over: int, by: Body | None) -> None:
        """Hit points reached 0."""
        for e in list(body.effects):
            if any(m["k"] == "death_ward" for m in e.get("mods", [])):
                body.effects.remove(e)
                body.hp = 1
                self.say(f"The ward on {body.name} keeps them standing", body)
                return
        for friend in self.bodies:
            if not isinstance(friend, Hero) or friend.side != body.side:
                continue
            for g in friend.build.grants:
                for t in g.node.get("on", []):
                    if t["on"] != "drop" or t["id"] in friend.sheet.auto_off or (friend is not body and not t.get("allies")):
                        continue
                    if not all(self.test(w, friend, {}) for w in t.get("when", [])) or any(friend.build.left(p) < n for p, n in t.get("spend", {}).items()):
                        continue
                    if s := t.get("save"):
                        dc = int(s["dc"]) + s["step"] * friend.sheet.used.get(t["id"], 0)
                        friend.sheet.used[t["id"]] = friend.sheet.used.get(t["id"], 0) + 1
                        body.hp = 1  # rolls while still on their feet
                        ok = self.d20(friend, "save", s["ability"], dc, friend.save_mod(s["ability"]), g.name)["ok"]
                        body.hp = 0
                        if not ok:
                            continue
                    for p, n in t.get("spend", {}).items():
                        friend.sheet.used[p] = friend.sheet.used.get(p, 0) + n
                    body.hp = min(body.max_hp, value(t["hp"], friend.env()))
                    self.say(f"{g.name}: {body.name} refuses to fall", body)
                    return
        self.drop_concentration(body)
        for e in list(body.effects):
            if e.get("fight") or e.get("form"):
                body.effects.remove(e)
        self.say(f"{body.name} goes down", body, down=body.id)
        if over >= body.max_hp and body.is_hero:
            body.sheet.death_failures = 3
        if body.side == "foes":
            self.xp += body.xp
            self.xp_from.append(body.name)
        for e in list(body.effects):  # marks can move on
            if e.get("moves") and (owner := self.body(e.get("by", ""))) and isinstance(owner, Hero):
                body.effects.remove(e)
                owner.effects.append({"id": f"loose:{e['id']}", "name": f"{e['name']} (free to move)", "by": owner.id, "conc": e.get("conc"), "spell": e.get("spell"), "until": e.get("until"), "carried": e})
        if by and body.side != by.side:
            for friend in self.alive(by.side):
                if isinstance(friend, Hero):
                    self.trigger(friend, "kill", body, mine=friend is by)

    def heal(self, target: Body, amount: int, by: Body | None = None) -> int:
        if target.has("no_heal"):
            self.say(f"{target.name} can't be healed right now", target)
            return 0
        before = target.hp
        target.hp = min(target.max_hp, before + max(0, amount))
        if before == 0 and target.hp and target.is_hero:
            target.sheet.death_failures = target.sheet.death_successes = 0
        return target.hp - before

    # --- effects that last ---

    def add_effect(self, target: Body, e: dict) -> None:
        for old in list(target.effects):
            if old["id"] == e["id"]:
                target.effects.remove(old)
        target.effects.append(e)
        if HELPLESS & set(e.get("conditions", [])):
            self.drop_concentration(target)
            for b in self.bodies:
                for old in [x for x in b.effects if x.get("needs_able") and x.get("by") == target.id]:
                    self.end(b, old)

    def end(self, body: Body, e: dict, quiet=False) -> None:
        if e not in body.effects:
            return
        body.effects.remove(e)
        if e.get("max_hp") or any(m["k"] == "max_hp" for m in e.get("mods", [])):
            body.hp = min(body.hp, body.max_hp)
        if e.get("form") and e.get("until_temp"):
            body.temp = 0
        if e.get("after") == "lethargic":
            self.add_effect(body, {"id": "lethargic", "name": "Lethargic", "by": body.id, "mods": [{"k": "lose_turn"}], "rounds": 2})
        if not quiet and not e.get("hidden"):
            self.say(f"{e['name']} ends for {body.name}", body)

    def concentrating(self, body: Body) -> str:
        """The spell they are concentrating on, if any."""
        return next((e.get("spell", "") for b in self.bodies for e in b.effects if e.get("conc") and e.get("by") == body.id), "")

    def drop_concentration(self, body: Body) -> None:
        lost = {e["name"] for b in self.bodies for e in b.effects if e.get("conc") and e.get("by") == body.id}
        for b in self.bodies:
            for e in list(b.effects):
                if e.get("conc") and e.get("by") == body.id:
                    self.end(b, e, quiet=True)
        if lost:
            self.say(f"{body.name} loses concentration: {', '.join(sorted(lost))} ends", body)

    def break_on(self, body: Body, what: str) -> None:
        """Invisibility and the like end when they act."""
        for e in list(body.effects):
            if e.get("breaks") == what or (what == "attack" and e.get("breaks") == "act"):
                self.end(body, e, quiet=e["id"] == "hidden")

    # --- turns ---

    def start_turn(self, body: Body) -> None:
        self.active = body
        self.had_turn.add(body.id)
        self.marks = set()
        self.reacted.discard(body.id)
        self.dodging.discard(body.id)
        self.eco = {"action": 1, "bonus": 1, "attacks": -1, "haste": 1 if body.has("haste") else 0, "slot_cast": 0, "attacked": 0}
        self._count_down(lambda e: e.get("by") == body.id)
        for e in list(body.effects):
            if e.get("tick") and e.get("tick_at") != "end":
                self._tick(body, e)
            if e.get("repeat") == "start" and e in body.effects:
                self._repeat(body, e)
        for m in list(body.mods("each_turn")):
            for o in m["ops"]:
                self.do([o], self.body(m["_effect"].get("by", "")) or body, [body], {"env": m["_effect"].get("env", {}), "quiet": True})
        if isinstance(body, Hero) and body.hp > 0:
            self.trigger(body, "turn")

    def _count_down(self, mine) -> None:
        """One round less for the effects that `mine` picks."""
        for b in self.bodies:
            for e in list(b.effects):
                if e.get("rounds") is not None and mine(e):
                    e["rounds"] -= 1
                    if e["rounds"] <= 0 and e in b.effects:
                        self.end(b, e, quiet=b is not self.hero and e["rounds"] == 0 and len(e.get("conditions", [])) == 0)

    def _tick(self, body: Body, e: dict) -> None:
        by = self.body(e.get("by", ""))
        self.do([e["tick"]], by or body, [body], {"env": e.get("env", {}), "dtype": e.get("type", ""), "label": e["name"], "dc": e.get("dc", 10), "ticking": True})

    def _repeat(self, body: Body, e: dict) -> None:
        kind, *rest = e["repeat"].split(":")
        vs = e.get("conditions", [])
        if kind == "check":
            dc = int(rest[1]) if len(rest) > 1 else e.get("dc", 10)
            result = self.check(body, {"str": "Athletics", "int": "Investigation"}.get(rest[0], ""), dc, rest[0])
        else:
            # The difficulty was fixed when it began; whoever caused it may be gone by now.
            result = self.save(body, {**(e.get("repeat_save") or e["save"]), "dc": e.get("dc", 10)}, self.body(e.get("by", "")), {}, vs)
        if result["ok"]:
            e["won"] = e.get("won", 0) + 1
            if e["won"] >= e.get("needs_successes", 1):
                self.end(body, e)
        else:
            e["lost"] = e.get("lost", 0) + 1
            if e.get("worse") and e["lost"] >= e.get("needs_failures", 1):
                e["conditions"] = [e.pop("worse")]
                e.pop("repeat", None)
                self.say(f"{body.name} is now {e['conditions'][0]}", body)
                if e["conditions"] == ["unconscious"]:
                    e["breaks"] = "damage"
                self.drop_concentration(body)

    def end_turn(self, body: Body) -> None:
        for b in self.bodies:
            b.effects[:] = [e for e in b.effects if not e.get("this_turn")]
        for e in list(body.effects):
            if e.get("tick") and e.get("tick_at") == "end":
                self._tick(body, e)
            if e in body.effects and e.get("repeat", "").split(":")[0] in ("end", "check"):
                self._repeat(body, e)
        for owner in self.bodies:
            for e in list(owner.effects):
                if e.get("zone") and body.hp > 0 and (body.id in e["zone_on"]):
                    if e.get("limit") is not None and e["limit"] <= 0:
                        self.end(owner, e)
                        continue
                    before = body.hp + body.temp
                    self.do(e["zone"], owner, [body], {"env": e.get("env", {}), "dtype": e.get("type", ""), "label": e["name"], "dc": e.get("dc", 10), "ticking": True, "cast_ability": e.get("cast_ability")})
                    if e.get("limit") is not None:
                        e["limit"] -= before - body.hp - body.temp
        if isinstance(body, Hero) and body.hp > 0:
            self.trigger(body, "turn_end")

    def begin(self, ambush=False) -> None:
        """A fight starts: who goes first, and what comes back to them for it."""
        hero = self.hero
        mine = self.d20(hero, "initiative", "dex", 0, [{"name": "Dexterity", "value": hero.mod("dex")}], "Initiative") if hero.able else {"total": 0}
        best = max(self.foes, key=lambda b: b.mod("dex"), default=None)
        theirs = self.tape.d(20) + (best.mod("dex") if best else 0)
        self.first = "party" if ambush or mine["total"] >= theirs else "foes"  # who hasn't seen them yet can't act against them
        self.initiative = {"player": mine["total"], "enemy": theirs, "first": "player" if self.first == "party" else "enemy"}
        if ambush:
            self.say(f"The fight begins; {hero.name} strikes unseen", hero)
        else:
            self.say(f"The fight begins; {'the party' if len(self.party) > 1 else hero.name} acts first" if self.first == "party" else "The fight begins; the enemy acts first", hero)
        for p in hero.build.pools.values():
            if p.get("initiative"):
                hero.sheet.used.pop(next(k for k, v in hero.build.pools.items() if v is p), None)
        self.trigger(hero, "initiative")

    initiative: dict | None = None

    def run(self, uses: list[dict]) -> None:
        """The whole round."""
        starting = self.fighting and self.round == 0 and bool(self.foes)
        if starting:
            self.begin(ambush=bool(uses) and bool(self.hero.effect("hidden")))
        self.round += 1 if self.fighting else 0
        self.round_marks = set()
        for side in ("party", "foes") if self.first == "party" or not self.fighting else ("foes", "party"):
            if side == "party":
                self.hero_turn(uses, extra=starting and self.hero.has("two_turns"))
                if self.fighting:
                    for b in [b for b in self.alive("party") if not b.is_hero]:
                        self.creature_turn(b)
            elif self.fighting:
                for b in self.foes:
                    self.creature_turn(b)
        if self.fighting:  # what was caused by someone who has fallen or left has no turn to count on
            self._count_down(lambda e: e.get("by") not in self.had_turn)
        if self.fighting and not self.foes:
            self.finish_fight()
        self.wear_out()

    def finish_fight(self) -> None:
        self.fighting, self.round = False, 0
        for b in self.bodies:
            for e in list(b.effects):
                if e.get("fight"):
                    self.end(b, e)
                elif e.get("rounds") is not None:
                    e["until"] = min(e.get("until") or 10 ** 9, self.now + max(1, e.pop("rounds") // 10))
                    e.pop("rounds", None)

    def hero_turn(self, uses: list[dict], extra=False) -> None:
        hero = self.hero
        self.start_turn(hero)
        if extra:
            self.eco["action"] += 1
            self.eco["bonus"] += 1
        if hero.hp == 0:
            self.death_save()
            if hero.hp == 0:
                return self.end_turn(hero)
        lost = "can't act: " + ", ".join(sorted(hero.conditions & HELPLESS)) if hero.conditions & HELPLESS else "loses the turn" if hero.has("lose_turn") else ""
        if lost:
            if uses:
                self.say(f"{hero.name} {lost}", hero)
            return self.end_turn(hero)
        for use in uses:
            if self.hero.hp == 0:
                break
            try:
                self.use(use)
            except Cant as exc:
                self.failed = True
                self.say(f"{hero.name} can't do that: {exc}", hero, refused=True)
        self.end_turn(hero)

    def death_save(self) -> None:
        sheet = self.hero.sheet
        r = self.d20(self.hero, "death", "", 10, [], "Death save")
        if self.main is None:
            self.main = r
        crit = min([20, *(m["value"] for m in self.hero.mods("death_crit"))])
        if r["die"] >= crit:
            self.heal(self.hero, 1)
            self.say(f"{self.hero.name} comes to", self.hero, r)
        elif r["ok"]:
            sheet.death_successes = min(3, sheet.death_successes + 1)
            if sheet.death_successes == 3:
                self.heal(self.hero, 1)
                self.say(f"{self.hero.name} pulls through and comes to", self.hero, r)
            else:
                self.say(f"{self.hero.name} is unconscious and holds on to life", self.hero, r)
        else:
            sheet.death_failures = min(3, sheet.death_failures + (2 if r["die"] == 1 else 1))
            self.say(f"{self.hero.name} is unconscious and slips closer to death", self.hero, r)

    # --- everyone else's turn ---

    def creature_turn(self, body: Creature) -> None:
        if body.hp == 0 or body.has("gone"):
            if body.has("gone"):
                self.start_turn(body)
                self.end_turn(body)
            return
        self.start_turn(body)
        if body.hp == 0:
            return
        lost = bool(body.conditions & HELPLESS) or body.has("lose_turn")
        if not lost and body.has("wisdom_or_lose_turn"):
            e = next(e for e in body.effects if any(m["k"] == "wisdom_or_lose_turn" for m in e.get("mods", [])))
            lost = not self.save(body, {"ability": "wis"}, None, {"dc": e.get("dc", 10)})["ok"]
        if not lost and body.has("confused"):
            lost = self.tape.d(10) <= 6
        if lost:
            what = sorted(body.conditions & HELPLESS - {"incapacitated"}) or sorted({e["name"].lower() for e in body.effects if e.get("mods") or e.get("conditions")})
            self.say(f"{body.name} loses the turn ({', '.join(what) or 'incapacitated'})", body)
        elif body.has("dominated"):
            mates = [b for b in self.alive(body.side) if b is not body]
            if mates:
                self.strike_with(body, mates[self.tape.d(len(mates)) - 1])
            else:
                self.say(f"{body.name} stands and waits for orders", body)
        elif body.has("no_attack") or body.has("no_melee") or body.has("gone_melee"):
            self.say(f"{body.name} can't get at anyone", body)
        else:
            pick = self.picks.get(body.id) if body.side == "party" else None
            self.member_acts(body, pick) if pick else self.creature_acts(body)
        if body.hp > 0:
            self.end_turn(body)

    def member_options(self, body: Creature) -> list[dict]:
        """What a party member can choose from: {id, name, target}."""
        if not body.able:
            return []
        out = []
        acts, used = body.body.get("acts", []), body.stats.used
        weapons = body.weapons()
        if weapons or body.body.get("multi"):
            out.append({"id": "attack", "name": f"attack with {weapons[0].name}" if weapons and weapons[0].kind == "monster" and weapons[0].name != "attack" else "attack", "target": "enemy"})
        for i, a in enumerate(acts):
            if a.get("spells"):
                for id_, _, times in [] if body.has("no_spells") else a["spells"]:
                    spell = self.pack.spells.get(id_, {})
                    heals = spell.get("target") == "ally" and any(o["op"] == "heal" for o in spell.get("ops", []))
                    if used.get(id_, 0) < times and spell.get("ops") and (heals or spell.get("target") in ("enemy", "enemies")):
                        out.append({"id": f"spell:{id_}", "name": f"cast {spell['name']}", "target": "ally" if heals else "enemy"})
            elif ("dc" in a or a.get("recharge") or a.get("day")) and not (a.get("recharge") and used.get(a["name"])) and not (a.get("day") and used.get(a["name"], 0) >= a["day"]):
                out.append({"id": f"act:{i}", "name": f"use {a['name']}", "target": "enemy"})
        others = [b for b in self.bodies if b.side == "party" and b is not body]
        if others:
            out += [{"id": "protect", "name": "stand in front of someone and take the attacks meant for them, with one attack of their own", "target": "ally"},
                    {"id": "help", "name": "give someone an opening for their next attack", "target": "ally"}]
        if any(b.hp == 0 for b in others):
            out.append({"id": "tend", "name": "bring someone who is down back to their feet", "target": "ally"})
        return [*out, {"id": "dodge", "name": "only defend themselves", "target": ""}, {"id": "fall_back", "name": "get out of reach", "target": ""}]

    def member_acts(self, body: Creature, pick: dict) -> None:
        for e in [e for e in body.effects if e["id"] in ("guards", "fell-back")]:
            body.effects.remove(e)
        if why := pick.get("refuses"):
            self.say(f"{body.name} refuses to do as told: {why}", body)
        act, target = pick.get("act", ""), self.body(pick.get("target", ""))
        options = {o["id"]: o for o in self.member_options(body)}
        if act not in options:
            act = "attack"
        if options.get(act, {}).get("target", "enemy") == "enemy" and target not in self.others(body):
            target = self.pick_target(body)
            if not target:
                return
        charmers = {e.get("by") for e in body.effects if "charmed" in e.get("conditions", [])}
        if target and target.id in charmers:
            return self.creature_acts(body)
        for a in body.body.get("acts", []):  # ready again for the next round
            if a.get("recharge") and body.stats.used.get(a["name"]) and self.tape.d(6) >= a["recharge"]:
                body.stats.used.pop(a["name"])
        if act.startswith("spell:") and (only := self.pack.spells[act[6:]].get("only")) and target.kind not in only:
            act = "attack"  # it does nothing to such a creature
        if act == "dodge":
            self.dodging.add(body.id)
            self.say(f"{body.name} keeps up their guard", body)
        elif act == "fall_back":
            self.add_effect(body, {"id": "fell-back", "name": "Out of reach", "by": body.id, "rounds": 2, "fight": True, "hidden": True})
            self.say(f"{body.name} falls back out of reach", body)
        elif act == "help":
            self.add_effect(target, {"id": "helped", "name": "Helped", "by": body.id, "rounds": 1, "mods": [{"k": "adv", "on": ["attack", "check"], "once": True}]})
            self.say(f"{body.name} gives {target.name} an opening", body)
        elif act == "protect":
            self.add_effect(body, {"id": "guards", "name": "Protecting", "by": body.id, "ward": target.id, "rounds": 2, "fight": True, "hidden": True})
            self.say(f"{body.name} stands in front of {target.name}", body)
            if foe := self.pick_target(body):
                self.strike_with(body, foe, most=1)
        elif act == "tend":
            r = self.check(body, "Medicine", 10)
            if r["ok"] and target.hp == 0:
                self.heal(target, 1, body)
                self.say(f"{body.name} gets {target.name} back on their feet", body, r, heal=1, target=target.id)
            else:
                self.say(f"{body.name} tries to help {target.name}, without success yet", body, r)
        elif act.startswith("spell:"):
            a = next(a for a in body.body["acts"] if any(s[0] == act[6:] for s in a.get("spells", [])))
            self.creature_casts(body, a, next(s for s in a["spells"] if s[0] == act[6:]), target)
        elif act.startswith("act:"):
            a = body.body["acts"][int(act[4:])]
            body.stats.used[a["name"]] = body.stats.used.get(a["name"], 0) + 1
            if "dc" in a:
                return self.creature_power(body, a, target)
            self.attack(body, next(w for w in body.weapons() if w.key == act), target)
        else:
            self.strike_with(body, target)

    def pick_target(self, body: Creature) -> Body | None:
        charmers = {e.get("by") for e in body.effects if "charmed" in e.get("conditions", [])}
        near = [b for b in self.others(body) if b.id not in charmers and not b.has("gone")]
        near = [b for b in near if not b.effect("fell-back")] or near
        if not near:
            return None
        weighted = [b for b in near for _ in range(2 if b.is_hero else 1)]
        target = weighted[self.tape.d(len(weighted)) - 1] if len(near) > 1 else near[0]
        return next((b for b in near if b.able and (e := b.effect("guards")) and e.get("ward") == target.id), target)

    def creature_acts(self, body: Creature) -> None:
        target = self.pick_target(body)
        if not target:
            self.say(f"{body.name} holds back", body)
            return
        if any(m["k"] == "sanctuary" for m in target.mods("sanctuary")):
            e = next(e for e in target.effects if e["id"] == "sanctuary")
            if not self.save(body, {"ability": "wis"}, None, {"dc": e.get("dc", 13)})["ok"]:
                self.say(f"{body.name} can't bring themselves to attack {target.name}", body)
                return
        acts, used = body.body.get("acts", []) if not body.form else body.form.get("acts", []), getattr(body, "stats").used
        for i, a in enumerate(acts):  # big things first, when they are ready
            ready = True
            if a.get("recharge"):
                if used.get(a["name"]):
                    ready = self.tape.d(6) >= a["recharge"]
                    if ready:
                        used.pop(a["name"])
            elif a.get("day"):
                ready = used.get(a["name"], 0) < a["day"]
            elif not a.get("spells"):
                continue
            if not ready:
                continue
            if a.get("spells"):
                if self.creature_spell(body, a, target):
                    return
                continue
            used[a["name"]] = used.get(a["name"], 0) + 1
            if "dc" in a:
                return self.creature_power(body, a, target)
            if "bonus" in a and a.get("damage"):
                w = next(w for w in body.weapons() if w.key == f"act:{i}")
                self.attack(body, w, target)
                return
        self.strike_with(body, target)

    def strike_with(self, body: Creature, target: Body, most: int = 99) -> None:
        """Its normal attacks."""
        weapons = body.weapons()
        everyday = [w for w in weapons if not next((a.get("recharge") or a.get("day") for a in body.body.get("acts", []) if a["name"] == w.name), None)]
        plan = []
        for name, n in body.body.get("multi") or [["", body.attack_count]]:
            w = next((w for w in everyday if w.name == name), None) or (everyday[0] if everyday else None)
            if w:
                plan += [w] * n
            elif power := next((a for a in body.body.get("acts", []) if a["name"] == name and "save" in a), None):
                self.creature_power(body, power, target)
        if not plan and not body.body.get("multi"):
            power = next((a for a in body.body.get("acts", []) if "save" in a and not a.get("recharge") and not a.get("day")), None)
            if power:
                return self.creature_power(body, power, target)
            self.say(f"{body.name} has no way to attack", body)
        if body.has("one_attack") or body.has("one_thing"):
            plan = plan[:1]
        plan = plan[:most]
        hits = 0
        for w in plan:
            if target.hp == 0 or body.hp == 0 or not body.able:
                more = self.pick_target(body)
                if not more or body.hp == 0 or not body.able:
                    break
                target, hits = more, 0
            dis = ["already hit by them"] if hits and target.has("multiattack_defense") else []
            hits += bool(self.attack(body, w, target, dis=dis))

    def creature_power(self, body: Creature, a: dict, target: Body) -> None:
        targets = self.others(body) if a.get("area") else [target]
        self.say(f"{body.name} uses {a['name']}", body)
        ops = []
        spec = {"ability": a["save"], "dc": a["dc"]}
        then = [{**o, "repeat_save": spec} if o.get("repeat") == "end" and "save" not in o else o for o in a.get("then", [])]
        if a.get("damage"):
            first, *more = a["damage"]
            ops.append({"op": "damage", "value": first[0], "type": first[1], "plus": more, "save": spec, "half": a.get("half"), "then": then})
        else:
            ops = [{**o, "save": spec} for o in then]
        self.do(ops, body, targets, {"dc": a["dc"], "label": a["name"]})

    def creature_spell(self, body: Creature, a: dict, target: Body) -> bool:
        """Casts something harmful if it has it and the dice agree. Heroes can counter it."""
        if body.has("no_spells"):
            return False
        used = body.stats.used
        harmful = [s for s in a["spells"] if self.pack.spells.get(s[0], {}).get("target") in ("enemy", "enemies") and self.pack.spells[s[0]].get("ops") and used.get(s[0], 0) < s[2]
                   and not (self.pack.spells[s[0]].get("only") and target.kind not in self.pack.spells[s[0]]["only"])]
        if not harmful or self.tape.d(2) == 1:
            return False
        self.creature_casts(body, a, max(harmful, key=lambda s: s[1]), target)
        return True

    def creature_casts(self, body: Creature, a: dict, chosen: list, target: Body) -> None:
        used = body.stats.used
        id_, level, _ = chosen
        spell = self.pack.spells[id_]
        used[id_] = used.get(id_, 0) + 1
        level = max(level, spell["level"])
        self.say(f"{body.name} casts {spell['name']}", body)
        for friend in self.others(body):
            if isinstance(friend, Hero) and friend.able and friend.id not in self.reacted and self.counter(friend, body, spell, level, spell["target"] == "enemy" and target is friend):
                return
        targets = self.others(body) if spell["target"] == "enemies" else [target]
        if level <= max([0, *(value(m["value"], m.get("_effect", {}).get("env", {})) for t in targets for m in t.mods("spell_ward"))]):
            self.say(f"The ward stops {spell['name']}", body)
            return
        self.do(spell["ops"], body, targets, {"dc": a["dc"], "spell": spell, "spell_id": id_, "spell_bonus": a.get("bonus") or a["dc"] - 8, "slot": level, "up": level - spell["level"], "label": spell["name"],
                                              "conc": bool(spell.get("concentration")), "dtype": (spell.get("types") or [""])[0]})

    # --- attacks ---

    def attack(self, by: Body, w: Weapon, target: Body, *, riders: list[dict] | None = None, spell: dict | None = None, ctx: dict | None = None, offhand=False, adv=(), dis=(), flurry=False,
               extra: str = "", reacts=True) -> bool:
        """One attack roll and all that follows. `riders`: what was chosen to happen on a hit."""
        ctx = dict(ctx or {})
        riders = riders if riders is not None else []
        adv, dis = list(adv), list(dis)
        ability = w.ability
        base = {"on": "attack", "ability": ability, "attack": w, "other": target, "spell": spell, "spell_id": ctx.get("spell_id", "")}
        for r in [r for r in riders if r["on"] == "attack" and not r.get("done")]:
            if r.get("ability") and ability not in r["ability"]:
                continue
            r["done"] = True
            self.pay_rider(by, r)
            self.do([o for o in r["ops"] if o["op"] not in ("mastery", "second_target")], by, [by], {**ctx, "label": r["name"]})
        brutal = [r for r in riders if r.get("group") == "brutal" and not r.get("done")] if by.effect("reckless") and "brutal" not in self.marks else []
        if target.has("blink") and self.tape.d(6) >= 4:
            self.say(f"{by.name} strikes at {target.name}, who has blinked out of the world", by)
            return False
        if w.bonus is not None:
            bonuses = [{"name": w.name, "value": w.bonus}]
        elif w.kind == "spell":
            env = by.env(ability=ability)
            bonuses = [{"name": SHORT[ability].capitalize(), "value": env["spell"]}, {"name": "Proficiency", "value": by.pb}]
        else:
            bonuses = [{"name": SHORT[ability].capitalize(), "value": by.env(ability=ability)["spell"] if ability not in ("str", "dex") else by.mod(ability)}]
            if w.trained or w.pact:
                bonuses.append({"name": "Proficiency", "value": by.pb})
        weak = [m for m in target.mods("attackers_bonus") if self.fits(m, target, {**base, "other": by})]
        bonuses += [{"name": m["_from"], "value": value(m["value"], {})} for m in weak]
        for m in weak:
            self.once(target, m)
        if brutal:  # gives up the advantage of reckless attack
            self.marks.add("brutal")
            by_adv = by.effect("reckless")
            by_adv["mods"] = [m for m in by_adv["mods"] if m["k"] != "adv"]
        if "heavy" in w.props and isinstance(by, Hero) and by.score("dex" if w.ranged else "str") < 13:
            dis.append("weapon too heavy")
        if by.effect("graze-vex") is None and (vex := next((e for e in target.effects if e["id"] == "vex" and e.get("by") == by.id), None)):
            adv.append("vexed")
            target.effects.remove(vex)
        guard = target.ac() + (sum(value(m["value"], {}) for m in target.mods("ac_ranged")) if w.ranged and w.kind != "spell" else 0)
        r = self.d20(by, "attack", ability, guard, bonuses, f"{w.name}", other=target, attack=w, spell=spell, spell_id=base["spell_id"], adv=adv, dis=dis)
        base["net"], base["die"] = r["net"], r["die"]
        hit, crit = r["ok"], r["crit"]
        if crit and r["die"] < 20:
            self.sums.append(f"For {by.name} a {r['die']} on the die is already a critical hit.")
        if brutal:
            by.effect("reckless")["mods"].insert(0, {"k": "adv", "on": "attack", "ability": ["str"]})
        if hit and not w.ranged and target.conditions & {"paralyzed", "unconscious"}:
            crit = True
        if crit and target.has("no_crit"):
            crit = r["crit"] = False
        if hit and not crit and reacts and not self._turned_aside(by, target, r):
            hit = False
            r["outcome"], r["ok"] = "failure", False
        self.eco["attacked"] = 1
        if hit and (images := target.effect("mirror-image")) and any(self.tape.d(6) >= 3 for _ in range(images["count"])):
            images["count"] -= 1
            self.say(f"{by.name} hits only an image of {target.name}, which bursts", by, r)
            if images["count"] <= 0:
                self.end(target, images)
            self.break_on(by, "attack")
            return False
        if not hit:
            return self._missed(by, w, target, r, base, ctx)

        rolled: list = []
        ctx["riders"] = riders
        parts = self._weapon_damage(by, w, target, base, ctx, crit, offhand, extra, rolled, brutal)
        after = []
        for x in [x for x in riders if x["on"] == "hit" and (not x.get("done") or (x.get("flurry") and flurry))]:
            if not self._rider_fits(by, x, w, target, flurry, base):
                continue
            x["done"] = True
            self.pay_rider(by, x)
            slot = x.get("slot_used", 0)
            env = {**by.env(slot=slot, up=slot - 1), "target_type": target.kind}
            for o in x["ops"]:
                if o["op"] == "damage" and "save" not in o:
                    parts.append([self.throw(o["value"], env, rolled, crit=crit), o.get("type") or w.type])
                else:
                    after.append((x, o, {**ctx, "slot": slot, "up": slot - 1, "label": x["name"], "cast_ability": x.get("cast_ability"), "conc": x.get("conc"), "spell_id": x.get("spell_id", ""),
                                         "dc": self.spell_dc(by, {"cast_ability": x.get("cast_ability")}) if x.get("spell_id") else None}))
        if other_type := next((x["as_type"] for x in riders if x.get("as_type") and x.get("done")), ""):
            parts = [[n, other_type if t == w.type else t] for n, t in parts]
        if any(x.get("instead") and x.get("done") for x in riders):
            parts = []  # an arrow that holds instead of hurting
        if w.ranged and w.kind != "spell" and target.has("resist_ranged"):
            parts = [[n // 2, t] for n, t in parts]
        parts = self._soften(target, parts, by, w) if reacts else parts
        dealt = self.deal(target, parts, by, crit=crit)
        kinds = ", ".join(dict.fromkeys(t for n, t in parts if n and t))
        nothing = f", but {self.held}" if not dealt and self.held else ""
        text = f"{by.name} {'critically ' if crit else ''}hits {target.name} with {w.name.lower() if w.kind != 'weapon' else 'the ' + w.name.lower()}{nothing or f' for {dealt} {kinds} damage'}".replace("  ", " ")
        if w.kind == "spell" and w.dice == "0":  # it holds or hinders, without hurting
            text = text.removesuffix(" for 0 damage")
        self.say(text, by, {**r, "damage_dice": rolled}, target=target.id, damage=dealt, held=bool(nothing) or None)
        # Told in the order it happens: the blow, then who went down.
        self._sort_down()
        self.break_on(by, "attack")
        if w.mastery and target.hp > 0:
            self.mastery(by, w, target, next((x["ops"][0]["name"] for x in riders if x.get("group") == "tactical"), w.mastery))
        if any(x.get("spell_id") == "divine-smite" and x.get("done") for x in riders) and "smite" not in self.marks:
            self.marks.add("smite")
            self.trigger(by, "smite", target)
        if by.has("spread_mark") and "spread_mark" not in self.marks and (e := target.effect("hunters-mark")) and e.get("by") == by.id and (near := next((b for b in self.others(by) if b is not target), None)):
            self.marks.add("spread_mark")
            n = self.deal(near, [[self.throw("1d(mark_die)", by.env()), "force"]], by)
            self.say(f"The mark flares over to {near.name} for {n}", by, target=near.id, damage=n)
        for x, o, c in after:
            if target.hp > 0 or o["op"] in ("hit_die_heal", "stay_hidden", "fact"):
                if not (x.get("spell_id") and x["on"] == "hit" and c.get("dc") is None):
                    c = {k: v for k, v in c.items() if v is not None}
                self.do([o], by, [target if o.get("target") != "self" else by], c)
        for o in w.then:
            if target.hp > 0:
                self.do([{**o}], by, [target], {"dc": 8 + by.pb + max(by.mod("str"), by.mod("dex")), "label": w.name, "die": r["die"]})
        if isinstance(by, Hero):
            for m in by.mods("push"):
                if ctx.get("spell_id") in m.get("_choice", []):
                    self.say(f"{target.name} is thrown back {m['value']} feet", target)
            if by.has("punch_and_grab") and w.kind == "unarmed" and target.hp > 0 and "grab" not in self.marks:
                self.marks.add("grab")
                self.do([{"op": "condition", "names": ["grappled"], "save": {"ability": "str", "dc": f"8+pb+{w.ability}"}, "rounds": 100, "repeat": "check:str"}], by, [target], {"label": "Grapple"})
        if reacts and dealt:
            self._answers(by, w, target)
        return True

    def _sort_down(self) -> None:
        """Puts "goes down" after the blow that did it."""
        *before, blow = self.events
        moved = []
        while before and (before[-1].get("down") or before[-1].get("xp")):
            moved.insert(0, before.pop())
        self.events = [*before, blow, *moved]

    def _rider_fits(self, by, x, w, target, flurry, base) -> bool:
        if x.get("flurry") and not flurry:
            return False
        if x.get("weapon") and not w.is_a(x["weapon"]) or x.get("_item") and w.item != x["_item"]:
            return False
        if x.get("per") and f"rider:{x['id']}" in self.marks:
            return False
        if x.get("group") == "cunning" and not self._sneaking:
            return False
        if x.get("group") == "brutal":
            return bool(by.effect("reckless"))
        return True

    _sneaking = False  # did sneak attack add to the hit being worked out?

    def pay_rider(self, by: Hero, x: dict) -> None:
        for p, n in (x.get("spend") or {}).items():
            by.sheet.used[p] = by.sheet.used.get(p, 0) + n
        if x.get("pays"):
            x["pays"]()
        if x.get("per"):
            self.marks.add(f"rider:{x['id']}")

    def _weapon_damage(self, by, w, target, base, ctx, crit, offhand, extra, rolled, brutal) -> list[list]:
        """All damage of one hit, as [amount, type]."""
        env = {**by.env(ability=ctx.get("cast_ability")), **ctx.get("env", {}), "slot": ctx.get("slot", 0), "up": ctx.get("up", 0), "target_type": target.kind}
        hit = {**base, "on": "damage", "dtype": w.type}
        low = max([0, *(m["value"] for m in self.mods(by, "min_damage_die", hit))])
        twice = False
        if "damage_twice" not in self.marks and any(True for _ in self.mods(by, "damage_twice", hit)):
            self.marks.add("damage_twice")
            twice = True
        type_ = w.type
        for m in self.mods(by, "damage_type", hit):
            if not m.get("better") or (w.type in target.resist("resist") | target.resist("immune") and m["type"] not in target.resist("resist") | target.resist("immune")):
                type_ = m["type"]
        amount = self.throw(w.dice, env, rolled, crit=crit, low=low, best=twice)
        if w.bonus is None and w.kind != "spell":
            mod = by.env(ability=w.ability)["spell"] if w.ability not in ("str", "dex") else by.mod(w.ability)
            if not offhand or mod < 0 or by.has("two_weapon"):
                amount += mod
        parts = [[max(0, amount), type_]]
        if extra:
            parts.append([self.throw(extra, env, rolled, crit=crit), "radiant" if w.type == "radiant" else type_])
        for d, t in w.more:
            parts.append([self.throw(d, env, rolled, crit=crit), t])
        if w.adv_damage and base["net"] > 0:
            parts.append([self.throw(w.adv_damage[0], env, rolled, crit=crit), w.adv_damage[1]])
        self._sneaking = False
        for m in list(self.mods(by, "damage", hit)):
            mark = f"damage:{m['_from']}"
            if m.get("per") in ("turn", "cast"):
                if mark in self.marks or (m["per"] == "cast" and mark in ctx.get("cast_marks", set())):
                    continue
                (self.marks if m["per"] == "turn" else ctx.setdefault("cast_marks", set())).add(mark)
            formula, e = m["value"], m.get("_effect") or {}
            if m.get("id") == "sneak":
                self._sneaking = True
                dice = env["sneak"] - sum(r.get("dice", 0) for r in ctx.get("riders", []) if r.get("group") == "cunning" and not r.get("done"))
                formula = f"{max(0, dice)}d6"
            if formula == "choice_score":
                formula = str(by.build.scores[by.build.choice_score.get(m["_path"], "str")])
            parts.append([self.throw(formula, {**env, **e.get("env", {})}, rolled, crit=crit), m.get("type") or type_])
        for m in self.mods(target, "marked", {**hit, "other": by}):
            e = m["_effect"]
            parts.append([self.throw(m["value"], {**by.env(), **e.get("env", {})}, rolled, crit=crit), m["type"]])
        if brutal:
            parts.append([self.throw("1d10 if level<17 else 2d10", env, rolled, crit=crit), type_])
        return parts

    def why_missed(self, target: Body, w: Weapon, r: dict) -> str:
        r = {**r, "natural": r["die"]}
        if not isinstance(target, Hero) or target.form:
            return blows.dodged(target, target.mod("dex"), r, w.ranged)
        shield = 2 if target.shield else 0
        armor = target.ac() - 10 - target.mod("dex") - shield
        return blows.missed(r, target, w.ranged, [(shield, f"{target.name}'s shield catches it"), (armor, f"{target.name}'s {'armor' if target.armor else 'protection'} turns it aside")])

    def _missed(self, by, w, target, r, base, ctx) -> bool:
        dealt = 0
        if w.mastery == "graze" and by.mod(w.ability) > 0:
            self.sums.append("The weapon's mastery Graze does the ability modifier as damage even on a miss.")
            dealt = self.deal(target, [[by.mod(w.ability), w.type]], by)
        if w.kind == "spell" and by.has("potent_cantrip") and (base["spell"] or {}).get("level") == 0:
            dealt = self.deal(target, [[self.throw(w.dice, {**by.env(ability=ctx.get("cast_ability"))}) // 2, w.type]], by)
        if ctx.get("miss_half"):
            dealt = self.deal(target, [[self.throw(w.dice, {**by.env(ability=ctx.get("cast_ability")), "slot": ctx.get("slot", 0), "up": ctx.get("up", 0)}) // 2, w.type]], by)
        self.say(f"{by.name} misses {target.name} with {w.name.lower() if w.kind != 'weapon' else 'the ' + w.name.lower()}" + ("" if dealt else self.why_missed(target, w, r)) + (f", but still deals {dealt} damage" if dealt else ""), by, r, target=target.id)
        self.break_on(by, "attack")
        if isinstance(by, Hero):
            self.trigger(by, "miss", target)
        return False

    def mastery(self, by: Body, w: Weapon, target: Body, name: str) -> None:
        if name in ("graze", "nick"):
            return
        dc = 8 + by.pb + by.mod(w.ability if w.ability in ("str", "dex") else "str")
        big = isinstance(target, Creature) and target.info.get("size", "") in ("Huge", "Gargantuan")
        match name:
            case "vex":
                self.add_effect(target, {"id": "vex", "name": "Vexed", "by": by.id, "rounds": 2, "mods": [], "hidden": True})
            case "sap":
                self.add_effect(target, {"id": "sap", "name": "Sapped", "by": by.id, "rounds": 1, "mods": [{"k": "dis", "on": "attack", "once": True}], "hidden": True})
            case "slow":
                self.add_effect(target, {"id": "slow", "name": "Slowed", "by": by.id, "rounds": 1, "mods": [{"k": "speed", "value": -10}], "hidden": True})
            case "push" if not big:
                self.say(f"{target.name} is pushed 10 feet away", target)
            case "topple":
                self.do([{"op": "condition", "names": ["prone"], "save": {"ability": "con", "dc": dc}, "rounds": 2}], by, [target], {"label": "Topple"})
            case "cleave" if "cleave" not in self.marks:
                if second := next((b for b in self.others(by) if b is not target), None):
                    self.marks.add("cleave")
                    self.attack(by, Weapon(**{**w.__dict__, "mastery": ""}), second, offhand=True)

    # --- answers to an attack ---

    def _reactions(self, body: Body, event: str):
        """What a hero could do about it, cheapest first: (name, trigger, pay)."""
        if not isinstance(body, Hero) or not body.able or body.hp == 0 or body.has("no_reactions"):
            return
        sheet, found = body.sheet, []
        for g in body.build.grants:
            for t in g.node.get("on", []):
                if t["on"] == event and t["id"] not in sheet.auto_off and all(self.test(w, body, {}) for w in t.get("when", [])):
                    if t.get("cost") == "reaction" and body.id in self.reacted:
                        continue
                    if all(body.build.left(p) >= n for p, n in t.get("spend", {}).items()):
                        found.append((len(t.get("spend", {})), g.name, t, None))
        for id_, known in body.build.spells.items():
            t = self.pack.spells[id_].get("on")
            if t and t["on"] == event and t["id"] not in sheet.auto_off and body.id not in self.reacted and not known.ritual_only and not body.has("no_spells") and not body.clumsy:
                if pay := self.payment(body, known, 0):
                    found.append((5, self.pack.spells[id_]["name"], t, (known, pay)))
        yield from sorted(found, key=lambda f: f[0])

    def _react(self, body: Hero, t: dict, paid) -> dict:
        """Pays for a reaction; returns the context its effects need."""
        if t.get("cost") == "reaction":
            self.reacted.add(body.id)
        for p, n in t.get("spend", {}).items():
            body.sheet.used[p] = body.sheet.used.get(p, 0) + n
        if not paid:
            return {}
        known, (slot, pay) = paid
        pay()
        spell = self.pack.spells[known.id]
        return {"slot": slot, "up": slot - spell["level"], "cast_ability": known.ability, "spell": spell, "spell_id": known.id}

    def _turned_aside(self, by: Body, target: Body, r: dict) -> bool:
        """After a hit: does it still hit once everyone has reacted?"""
        for friend in [b for b in self.alive(target.side) if isinstance(b, Hero)]:
            for name, t, paid in ((n, t, p) for _, n, t, p in self._reactions(friend, "enemy_hit")):
                if by.side == friend.side or r["total"] - most(t["value"], friend.env()) >= r["target"]:
                    continue
                self._react(friend, t, paid)
                less = self.throw(t["value"], friend.env())
                r["bonuses"].append({"name": name, "value": -less})
                r["total"] -= less
                if r["total"] < r["target"]:
                    self.say(f"{name}: {friend.name} spoils the attack", friend)
                    return False
        for _, name, t, paid in list(self._reactions(target, "hit")):
            if t["do"] == "ac" and r["total"] < r["target"] + t["value"]:
                self._react(target, t, paid)
                if not t.get("one"):
                    self.add_effect(target, {"id": "shield", "name": name, "by": target.id, "rounds": 1, "mods": [{"k": "ac", "value": t["value"]}], "hidden": True})
                self.sums.append(f"{name} raises the armor class from {r['target']} to {r['target'] + t['value']}, and that is what this attack had to reach.")
                self.say(f"{target.name} {'casts' if paid else 'uses'} {name}; the attack glances off", target)
                return False
        return True

    def _soften(self, target: Body, parts: list[list], by: Body, w: Weapon) -> list[list]:
        """Reactions that take the edge off a hit."""
        total = sum(n for n, _ in parts)
        for _, name, t, paid in list(self._reactions(target, "hit")):
            if t["do"] == "half":
                self._react(target, t, paid)
                self.say(f"{name}: {target.name} halves the damage", target)
                if t.get("lasting"):
                    self.add_effect(target, {"id": t["id"], "name": name, "by": target.id, "mods": [{"k": "resist", "types": [k for _, k in parts]}], "this_turn": True, "hidden": True})
                return [[n // 2, k] for n, k in parts]
            if t["do"] == "reduce":
                if t.get("ranged") and (not w.ranged or w.kind == "spell"):
                    continue
                env = target.env()
                if t.get("types", "all") != "all" and "bps" in str(t["types"]) and target.level < 13 and not {k for _, k in parts} & {"bludgeoning", "piercing", "slashing"}:
                    continue
                self._react(target, t, paid)
                less = self.throw(t["value"], env)
                self.say(f"{name}: {target.name} takes {min(less, total)} off the damage", target)
                out, left = [], less
                for n, k in parts:
                    cut = min(n, left)
                    out.append([n - cut, k])
                    left -= cut
                if not any(n for n, _ in out) and t.get("zero") and all(target.build.left(p) >= n for p, n in t.get("zero_spend", {}).items()) and t["id"] + "-back" not in target.sheet.auto_off:
                    for p, n in t["zero_spend"].items():
                        target.sheet.used[p] = target.sheet.used.get(p, 0) + n
                    self.say(f"{target.name} turns the blow back on {by.name}", target)
                    self.do([{**o, "type": o.get("type") or parts[0][1]} for o in t["zero"]], target, [by], {"label": name})
                return out
        return parts

    def _answers(self, by: Body, w: Weapon, target: Body) -> None:
        """What comes back at whoever hurt them."""
        if not w.ranged and w.kind != "spell":
            for m in list(target.mods("thorns")):
                n = self.deal(by, [[self.throw(m["value"], {}), m["type"]]], target, reacts=False)
                self.say(f"{m['_from']} burns {by.name} for {n}", target)
        if by.hp > 0 and target.hp > 0:
            self.answer_harm(target, by, melee=not w.ranged and w.kind != "spell")

    def answer_harm(self, target: Body, by: Body, melee=False) -> None:
        for _, name, t, paid in list(self._reactions(target, "hurt")):
            if t.get("melee") and not melee:
                continue
            ctx = self._react(target, t, paid)
            self.say(f"{target.name} answers with {name}", target)
            self.do(t["do"], target, [by], {**ctx, "label": name, "reaction": True})
            return

    def counter(self, hero: Hero, caster: Body, spell: dict, level: int, alone: bool) -> bool:
        """`alone`: the spell is meant for this hero and nobody else."""
        for _, name, t, paid in list(self._reactions(hero, "enemy_spell")):
            if t.get("cancel"):  # a thing that swallows the magic
                used, pool = hero.sheet.used, t["pool"]
                if level > t["cancel"] or t.get("alone") and not alone or not t.get("fills") and hero.build.left(pool) < level:
                    continue
                self._react(hero, t, paid)
                used[pool] = max(0, used.get(pool, 0) + (-level if t.get("fills") else level))
                self.say(f"{name} swallows {spell['name']} before it takes hold", hero)
                return True
            ctx = self._react(hero, t, paid)
            self.say(f"{hero.name} casts {name}", hero)
            if not self.save(caster, t["save"], hero, ctx)["ok"]:
                self.say(f"{spell['name']} fizzles out", hero)
                return True
            return False
        return False

    # --- things that happen by themselves ---

    def trigger(self, hero: Hero, event: str, other: Body | None = None, mine=True, ctx: dict | None = None) -> None:
        for g in hero.build.grants:
            for t in g.node.get("on", []):
                if t["on"] != event or t["id"] in hero.sheet.auto_off or not isinstance(t["do"], list) or (not mine and not t.get("allies")):
                    continue
                if t.get("fight") and not self.fighting or hero.level < t.get("min_level", 1):
                    continue
                if not all(self.test(w, hero, {"other": other}) for w in t.get("when", [])):
                    continue
                if (p := t.get("only_if_empty")) and hero.build.left(p) > 0:
                    continue
                if any(hero.build.left(p) < n for p, n in t.get("spend", {}).items()):
                    continue
                if t.get("cost") == "reaction":
                    if hero.id in self.reacted:
                        continue
                    self.reacted.add(hero.id)
                done = len(self.events)
                changed = self.do(t["do"], hero, [other or hero], {**(ctx or {}), "label": g.name, "auto": True})
                if changed or len(self.events) > done:
                    for p, n in t.get("spend", {}).items():
                        hero.sheet.used[p] = hero.sheet.used.get(p, 0) + n
