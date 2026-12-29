"""What abilities and spells do, one small method for each word of the rules pack."""
import re
from copy import deepcopy

from .. import blows
from .bodies import Body, Creature, Hero, Weapon
from . import items as things
from .build import SHORT, Known
from .dice import show, value

NAMES = {"action": "action", "bonus": "bonus action"}


class Cant(Exception):
    """The rules don't allow it. The text is shown to the player and told to the narrator."""


class Ops:
    # --- what was asked for ---

    def use(self, use: dict) -> None:
        """One thing the character does. `use`: id, targets, slot, riders and whatever the ability asks for."""
        id_, _, rest = use["id"].partition(":")
        hero: Hero = self.hero
        if hero.has("one_thing") and (self.eco["action"] < 1 or self.eco["bonus"] < 1) and id_ != "check":
            raise Cant("only one thing at a time while dazed")
        match id_:
            case "attack":
                self.use_attack(use, rest)
            case "spell":
                self.use_spell(use, rest)
            case "do":
                self.use_ability(use, rest)
            case "basic":
                self.use_basic(use, rest)
            case "item":
                self.use_item(use, rest, "bonus")
            case "check":
                self.use_check(use)
            case "loose":
                self.move_mark(use, rest)
            case _:
                raise Cant("unknown action")

    def pay(self, cost: str) -> None:
        if cost in ("free", "none", "reaction"):
            return
        if cost in ("long", "minute"):
            if self.fighting:
                raise Cant("it takes too long for a fight")
            cost = "action"
        if cost == "attack":
            return self.pay_attack()
        if self.eco[cost] < 1:
            raise Cant(f"the {NAMES[cost]} is already used this turn")
        self.eco[cost] -= 1

    def pay_attack(self) -> None:
        """One attack of the Attack action, starting the action if needed."""
        if self.eco["attacks"] < 1:
            if self.eco["action"] < 1 and self.eco["haste"]:
                self.eco["haste"], self.eco["attacks"] = 0, 1
            else:
                self.pay("action")
                self.eco["attacks"] = 1 if self.hero.has("one_attack") else self.hero.attack_count
        self.eco["attacks"] -= 1

    def targets_of(self, use: dict, kind: str, most: int = 99) -> list[Body]:
        """Who it is aimed at: what was picked, or the obvious one."""
        asked = [b for t in use.get("targets", []) if (b := self.body(t))]
        hero, foes, party = self.hero, self.foes, self.party
        match kind:
            case "self" | "":
                return [hero]
            case "party":
                return party
            case "ally":
                return [b for b in asked if b.side == "party"][:1] or [hero]
            case "allies":
                picked = [b for b in asked if b.side == "party"] or [hero, *(b for b in party if b is not hero)]
                return picked[:most]
            case "enemy" | "one":
                picked = [b for b in asked if b is not hero and b.hp > 0] or foes
                if not picked:
                    raise Cant("there is nobody to aim at")
                return picked[:1]
            case "enemies" | "foes" | "any_many":
                picked = [b for b in asked if b is not hero and b.hp > 0] or foes
                if not picked and kind != "any_many":
                    raise Cant("there is nobody to aim at")
                return picked[:most]
            case "any":
                return asked[:1] or foes[:1] or [hero]
            case "dead":
                fallen = [b for b in self.bodies if b.side == "party" and b.hp == 0]
                return [b for b in asked if b.hp == 0][:1] or fallen[:1]
        return [hero]

    # attacks

    def use_attack(self, use: dict, key: str) -> None:
        hero: Hero = self.hero
        weapons = hero.weapons()
        w = weapons.get(key)
        if not w:
            raise Cant("they don't have that weapon")
        if hero.has("no_attack"):
            raise Cant("not in this form")
        if use.get("offhand"):
            return self.use_offhand(use, w)
        if why := self.unwieldy(w):
            raise Cant(why)
        targets = self.targets_of(use, "enemies" if len(use.get("targets", [])) > 1 else "enemy")
        if not w.ranged and all(t.has("gone_melee") for t in targets):
            raise Cant("the cage is in the way")
        riders = self.riders(use, "attack")
        self.ammo(w)
        self.draw(w)
        if w.item:
            self.eco["light"] = w.item if w.light else ""
        first = True
        count = use.get("times", 99)
        i = 0
        while count > 0 and (first or self.eco["attacks"] > 0):
            standing = [t for t in targets if t.hp > 0] or self.foes
            if not standing:
                break
            self.pay_attack()
            if first and w.pact or w.kind in ("weapon", "unarmed"):
                extra = max([0, *(m["value"] for m in hero.mods("attacks") if "pact_weapon" in m.get("when", []) and w.pact)])
                if first and extra > hero.attack_count and not hero.has("one_attack"):
                    self.eco["attacks"] += extra - hero.attack_count
            target = standing[min(i, len(standing) - 1)]
            self.attack(hero, w, target, riders=riders)
            if any(o["op"] == "second_target" for r in riders if r.get("done") and not r.get("spread") for o in r["ops"]):
                next(r for r in riders if any(o["op"] == "second_target" for o in r["ops"]))["spread"] = True
                if other := next((b for b in self.foes if b is not target), None):
                    self.attack(hero, w, other, riders=[])
            first = False
            count -= 1
            i += 1

    def unwieldy(self, w: Weapon) -> str:
        if w.item and "two-handed" in w.props and self.hero.shield and not self.hero.form and not self.hero.has("free_shield"):
            return "it needs both hands, and they carry a shield"
        return ""

    def ammo(self, w: Weapon) -> None:
        """Arrows and bolts are counted when they are on the list; nobody is stopped for not writing them down."""
        if "ammunition" not in w.props:
            return
        for key, (item, _, ref) in sorted(self.hero.gear.items(), key=lambda g: (not g[1][0].equipped, bool(self.magic_ammo(g[0])))):  # what is in hand, then the ordinary kind
            if ref in ("arrows", "bolts", "bullets-sling", "needles", "bullets-firearm") and item.count > 0:
                kind = {"arrows": "bow", "bolts": "crossbow", "bullets-sling": "sling", "needles": "blowgun", "bullets-firearm": ("pistol", "musket")}[ref]
                name = w.ref
                if (ref == "arrows" and name in ("longbow", "shortbow")) or (ref != "arrows" and any(k in name for k in ([kind] if isinstance(kind, str) else kind))):
                    self.spent_items.append(key)
                    if extra := self.magic_ammo(key):
                        self.add_effect(self.hero, {"id": "ammunition", "name": item.name, "by": self.hero.id, "mods": [{**m, "_item": w.item} for m in extra.get("mods", [])], "this_turn": True, "hidden": True})
                        w.then = [*w.then, *extra.get("hit", [])]
                    return

    def magic_ammo(self, key: str) -> dict:
        return things.of(self.pack, self.hero.items[key])[1].get("ammo") or {}

    def draw(self, w: Weapon) -> None:
        """The weapon in use is the one in hand."""
        if w.item in self.hero.gear:
            item = self.hero.gear[w.item][0]
            if not item.equipped:
                for other, gear, _ in self.hero.gear.values():
                    if gear.get("weapon") and other is not item and things.of(self.pack, other)[1].get("kind") in (None, "weapons"):  # a staff stays in the other hand
                        other.equipped = False
                item.equipped = True

    def use_offhand(self, use: dict, w: Weapon) -> None:
        """The extra attack with a second light weapon."""
        if not self.eco.get("light") or not w.light or (w.item == self.eco["light"] and self.hero.gear[w.item][0].count < 2):
            raise Cant("that takes an attack with a light weapon first, and another light weapon in the other hand")
        if "offhand" in self.marks:
            raise Cant("already done this turn")
        nick = "nick" in (w.mastery, self.hero.weapons().get(self.eco["light"], w).mastery)
        if not nick:
            self.pay("bonus")
        self.marks.add("offhand")
        self.attack(self.hero, w, self.targets_of(use, "enemy")[0], riders=self.riders(use, "attack"), offhand=True)

    def riders(self, use: dict, moment: str) -> list[dict]:
        """The chosen extras, checked: known, affordable and not too many of one kind. Paid for when they happen."""
        hero: Hero = self.hero
        groups: dict[str, int] = {}
        out, spent = [], {}
        for asked in use.get("riders", []):
            id_, _, slot = asked.partition("@")
            r = self.find_rider(id_)
            if not r:
                raise Cant(f"{id_.replace('-', ' ')} isn't something they can do")
            if group := r.get("group"):
                g = next(g.node["groups"][group] for g in hero.build.grants if group in g.node.get("groups", {}))
                top = value(g["max"], hero.env()) if group != "metamagic" else max([1, *(m["value"] for m in self.mods(hero, "metamagic", {}))])
                if not r.get("stacks"):
                    groups[group] = groups.get(group, 0) + 1
                if groups.get(group, 0) > top:
                    raise Cant(f"only {top} of {g['name']} at a time")
                if g.get("needs") == "reckless" and not hero.effect("reckless") and "reckless-attack" not in use["riders"]:
                    raise Cant(f"{g['name']} needs a reckless attack")
            for need in r.get("needs", []):
                if why := self.lacks(need):
                    raise Cant(why)
            free = group == "metamagic" and hero.has("free_metamagic") and self.test_free_meta()
            spend = {} if free else r.get("spend", {})
            for p, n in spend.items():
                spent[p] = spent.get(p, 0) + n
                if hero.build.left(p) < spent[p]:
                    swap = self.swap_for(p)
                    if not swap:
                        raise Cant(f"no {hero.build.pools[p]['name'].lower() if p in hero.build.pools else p} left")
                    r["pays"] = swap
                    spend = {}
            r["spend"] = spend
            if r.get("bonus"):
                if self.eco["bonus"] < 1:
                    raise Cant("the bonus action is already used this turn")
                r["pays"] = lambda: self.pay("bonus")
            if r.get("slot") or r.get("spell_id"):
                self._rider_slot(hero, r, int(slot or 0))
            out.append(r)
        return out

    def test_free_meta(self) -> bool:
        if "free_meta" in self.marks or not self.hero.effect("innate-sorcery"):
            return False
        self.marks.add("free_meta")
        return True

    def _rider_slot(self, hero: Hero, r: dict, slot: int) -> None:
        """A smite is a spell with its own casting time; Eldritch smite only burns a slot."""
        if spell_id := r.get("spell_id"):
            spell, known = self.pack.spells[spell_id], hero.build.spells[spell_id]
            if hero.has("no_spells") or hero.clumsy:
                raise Cant("they can't cast spells right now")
            if not (paid := self.payment(hero, known, slot)):
                raise Cant(f"no spell slot left for {spell['name']}")
            level, pay = paid
            r |= {"slot_used": level, "cast_ability": known.ability, "conc": bool(spell.get("concentration"))}

            def pays():
                self.pay("bonus")
                pay()
                if spell.get("concentration"):
                    self.drop_concentration(hero)

            if self.eco["bonus"] < 1:
                raise Cant("the bonus action is already used this turn")
            r["pays"] = pays
        else:
            level = slot or next((i for i in range(1, 10) if hero.build.slots_left(i)), 0)
            if not level or not hero.build.slots_left(level):
                raise Cant("no spell slot left")
            r["slot_used"] = level
            r["pays"] = lambda: self.take_slot(hero, level)

    def find_rider(self, id_: str) -> dict | None:
        for g in self.hero.build.grants:
            for r in g.node.get("riders", []):
                if r["id"] == id_:
                    return {**deepcopy(r), "path": g.path}
        if (known := self.hero.build.spells.get(id_)) and (r := self.pack.spells[id_].get("rider")):
            return {**deepcopy(r), "spell_id": known.id}
        return None

    def lacks(self, need: str) -> str:
        """Why a requirement isn't met, or nothing."""
        hero: Hero = self.hero
        kind, _, rest = need.partition(":")
        build = hero.build
        pool = lambda: build.pools.get(rest, {}).get("name", rest).lower()  # noqa: E731
        match kind:
            case "no_heavy":
                return "" if hero.worn("no_heavy") else "not in heavy armor"
            case "not":
                return f"{hero.effect(rest)['name']} is already going on" if hero.effect(rest) else ""
            case "effect":
                return "" if hero.effect(rest) else f"only while {rest.replace('-', ' ')}"
            case "item":
                return "" if any(ref == rest for _, _, ref in hero.gear.values()) else f"needs {self.pack.equipment[rest]['name'].lower()}"
            case "spent":
                return "" if build.left(rest) < build.pools.get(rest, {}).get("max", 0) else f"all {pool()} are still there"
            case "empty":
                return "" if build.left(rest) == 0 else f"only when no {pool()} is left"
            case "has":
                return "" if build.left(rest) else f"no {pool()} left"
            case "spent_slot":
                return "" if build.slots_left(int(rest)) < build.slots[int(rest) - 1] else "no such slot is spent"
            case "spent_slots":
                return "" if any(n > 0 for n in hero.sheet.slots_used) else "no slots are spent"
            case "no_fight":
                return "not in a fight" if self.fighting else ""
            case "monk":
                return "" if hero.is_monk or hero.form else "not in armor or with a shield"
            case "dark":
                return "" if self.dark else "only in dim light or darkness"
            case "bloodied_ally":
                return "" if any(b.bloodied or b.hp == 0 for b in self.party) else "nobody is badly wounded"
            case "familiar":
                return "" if hero.effect("familiar") else "the familiar isn't there"
            case "mastery":
                return "" if build.masteries else "no weapon mastery"
        return ""

    def swap_for(self, pool: str):
        """Another way to pay when a pool is empty, such as three sorcery points for the dragon wings."""
        hero: Hero = self.hero
        p = hero.build.pools.get(pool, {})
        if (swap := p.get("swap")) and hero.level >= p.get("swap_level", 1):
            if all(hero.build.left(k) >= n for k, n in swap.items()):
                return lambda: [hero.sheet.used.__setitem__(k, hero.sheet.used.get(k, 0) + n) for k, n in swap.items()]
        if low := p.get("swap_slot"):
            level = next((i for i in range(low, 10) if hero.build.slots_left(i)), 0)
            if level:
                return lambda: self.take_slot(hero, level)
        return None

    # class abilities

    def ability(self, id_: str):
        """(action, grant or effect it comes from)"""
        for g in self.hero.build.grants:
            for a in g.node.get("acts", []):
                if a["id"] == id_:
                    return a, g
        for e in self.hero.effects:
            for a in e.get("acts", []):
                if f"{e['id']}/{a['id']}" == id_:
                    return a, e
        return None, None

    def use_ability(self, use: dict, id_: str) -> None:
        hero: Hero = self.hero
        a, source = self.ability(id_)
        if not a:
            raise Cant("they don't have that ability")
        if hero.level < a.get("min_level", 1):
            raise Cant(f"from level {a['min_level']}")
        for need in a.get("needs", []):
            if why := self.lacks(need):
                raise Cant(why)
        if a.get("casts"):
            return self.use_item_spell(use, a)
        if a.get("magic") and hero.has("no_spells") and not hero.has("beast_spells"):
            raise Cant("no magic right now")
        if a.get("per") and f"act:{id_}" in self.marks:
            raise Cant("already done this turn")
        if a.get("first") and self.eco["attacked"]:
            raise Cant("only before attacking")
        spend, swap, slot, charge = a.get("spend", {}), None, 0, 0
        if a.get("item"):
            charge, spend = self.item_cost(use, a)
        for p, n in spend.items():
            if hero.build.left(p) < n:
                swap = self.swap_for(p)
                if not swap and a.get("or_slot"):
                    level = next((i for i in range(1, 10) if hero.build.slots_left(i)), 0)
                    swap = (lambda: self.take_slot(hero, level)) if level else None
                if not swap:
                    raise Cant(f"no {hero.build.pools[p]['name'].lower() if p in hero.build.pools else p} left")
                spend = {}
        if a.get("slot"):
            slot = use.get("slot") or next((i for i in range(1, 10) if hero.build.slots_left(i)), 0)
            if not slot or not hero.build.slots_left(slot):
                raise Cant("no spell slot left")
        env = isinstance(source, dict) and source.get("env") or {}
        top = value(a["max"], hero.env()) if a.get("max") else 99
        targets = self.targets_of(use, a.get("target", "self"), top)
        if only := a.get("only"):
            targets = [t for t in targets if t.kind in only]
            if not targets:
                raise Cant(f"it only works on {' and '.join(only)}")
        if (need := a.get("needs_target")) and not any((e := t.effect(need)) and e.get("by") == hero.id for t in targets):
            targets = [t for t in self.bodies if (e := t.effect(need)) and e.get("by") == hero.id][:1]
            if not targets:
                raise Cant("nobody carries it")
        if a.get("picks_spell") and not self.pack.spells.get(use.get("spell", "")):
            raise Cant("pick a spell first")
        cost = a["cost"]
        fleet = id_.startswith("step-of-the-wind") and hero.has("fleet_step") and self.eco["bonus"] < 1 and "fleet" not in self.marks
        if fleet:
            self.marks.add("fleet")
        else:
            self.pay(cost)
        if a.get("per"):
            self.marks.add(f"act:{id_}")
        for p, n in spend.items():
            hero.sheet.used[p] = hero.sheet.used.get(p, 0) + n
        if swap:
            swap()
        if slot:
            self.take_slot(hero, slot)
        if a.get("ends_concentration"):
            self.drop_concentration(hero)
        if a.get("consume"):
            self.spent_items.append(a["item"])
        label = a.get("label", a["name"])
        if a.get("item") or any(o["op"] not in ("fact", "attack", "cast", "cast_known", "check") for o in a["ops"]):
            self.say(f"{hero.name} uses {label}" + (f" on {targets[0].name}" if a.get("consume") and targets and targets[0] is not hero and a.get("target") == "ally" else ""), hero)
        ctx = {"label": label, "slot": slot or charge, "up": max(0, charge - 1), "env": env, "use": use, "dtype": (source.get("type", "") if isinstance(source, dict) else ""), "act": a, "level": hero.level}
        if a.get("conc"):  # held by concentration like the spell it is
            self.drop_concentration(hero)
            ctx |= {"conc": True, "spell_id": a["conc"]}
        if a.get("item"):
            ctx |= {k: v for k, v in {"dc": a.get("dc"), "spell_bonus": a.get("attack")}.items() if v is not None}
        if isinstance(source, dict):
            ctx |= {"dc": source.get("dc"), "cast_ability": source.get("cast_ability"), "slot": env.get("slot", 0), "up": env.get("up", 0), "from_effect": source, "spell": self.pack.spells.get(source.get("spell", ""))}
            ctx = {k: v for k, v in ctx.items() if v is not None}
            if source.get("grows"):
                ctx["env"] = {**env, "rounds": source.get("age", 0)}
        self.do(a["ops"], hero, targets, ctx)
        if any(o["op"] in ("damage", "condition", "sear") for o in a["ops"]):
            self.break_on(hero, "act")

    def use_basic(self, use: dict, what: str) -> None:
        hero = self.hero
        if what in ("grapple", "shove"):
            target = self.targets_of(use, "enemy")[0]
            self.pay_attack()
            ability = "dex" if hero.is_monk and hero.mod("dex") > hero.mod("str") else "str"
            resist = max(("str", "dex"), key=lambda a: sum(b["value"] for b in target.save_mod(a)))
            spec = {"ability": resist, "dc": f"8+pb+{ability}"}
            if what == "grapple":
                self.do([{"op": "condition", "names": ["grappled"], "save": spec, "rounds": 100, "repeat": "check:str"}], hero, [target], {"label": "Grapple"})
            else:
                self.do([{"op": "condition", "names": ["prone"], "save": spec, "rounds": 2}], hero, [target], {"label": "Shove"})
            return
        if what in ("dash", "disengage", "hide") and self.eco["action"] < 1 and self.eco["haste"]:
            self.eco["haste"] = 0
        else:
            self.pay("action")
        match what:
            case "dodge":
                self.do([{"op": "dodge"}], hero, [hero], {})
            case "hide":
                self.do([{"op": "hide"}], hero, [hero], {})
            case "help":
                friend = next((b for t in use.get("targets", []) if (b := self.body(t)) and b is not hero and b.side == "party"), None) or next((b for b in self.party if b is not hero), None)
                if not friend:
                    raise Cant("there is nobody to help")
                self.add_effect(friend, {"id": "helped", "name": "Helped", "by": hero.id, "rounds": 1, "mods": [{"k": "adv", "on": ["attack", "check"], "once": True}]})
                self.say(f"{hero.name} helps {friend.name}", hero)
            case "dash":
                self.say(f"{hero.name} dashes", hero)
            case "disengage":
                self.say(f"{hero.name} pulls back without giving an opening", hero)
            case "stand":
                for e in list(hero.effects):
                    if "prone" in e.get("conditions", []):
                        self.end(hero, e, quiet=True)
                self.eco["action"] += 1
                self.say(f"{hero.name} gets up", hero)
            case "escape":
                for e in [e for e in hero.effects if (e.get("repeat") or "").startswith("check")]:
                    self._repeat(hero, e)
            case _:
                raise Cant("unknown action")

    def use_check(self, use: dict) -> None:
        """A skill check the judge asked for."""
        hero = self.hero
        if self.fighting and use.get("cost", "action") == "action":
            self.pay("action")
        adv, dis = (["the circumstances"] if use.get("edge") == "advantage" else []), (["the circumstances"] if use.get("edge") == "disadvantage" else [])
        ability = ""
        skill = use["skill"]
        low = skill.casefold()
        for short, long in SHORT.items():
            if low.startswith(long):
                ability, skill = short, ""
        if low.endswith("save") and ability:
            r = self.d20(hero, "save", ability, use["dc"], hero.save_mod(ability) + use.get("extra", []), use["skill"], adv=adv, dis=dis)
            self.main = self.main or r
        else:
            r = self.check(hero, skill, use["dc"], ability, adv, dis, use.get("extra", []), label=use["skill"])
        if not r["ok"] and r["die"] != 1 and use["dc"] - r["total"] <= 2:
            r["outcome"] = "success at a cost"
        self.say(f"{hero.name}: {use['skill']}, {r['outcome']}", hero, r)
        if skill == "Stealth" and r["ok"] and not self.fighting:  # still unseen when a fight starts soon after
            self.add_effect(hero, {"id": "hidden", "name": "Hidden", "by": hero.id, "mods": [{"k": "attackers_dis"}], "breaks": "attack", "until": self.now + 30})
        if (dice := use.get("harm")) and r["outcome"] not in ("success", "critical success"):
            n = self.throw(dice, {})
            n = max(1, n // 2) if r["outcome"] == "success at a cost" else n
            taken = self.deal(hero, [[n, "bludgeoning"]], None)
            self.say(f"{hero.name} is hurt for {taken}", hero)
            self._sort_down()

    # things

    def use_item(self, use: dict, key: str, cost: str) -> None:
        item = self.hero.items.get(key)
        if not item:
            raise Cant("they don't have that")
        potion = potion_of(self.pack, item)
        if not potion:
            self.pay("action")
            self.say(f"{self.hero.name} uses {item.name}", self.hero)
            return
        self.pay(cost)
        target = self.targets_of(use, "ally")[0]
        n = self.heal(target, self.throw(potion, {}))
        self.spent_items.append(key)
        self.say(f"{target.name} drinks {item.name.lower()} and regains {n} hit points" if target is self.hero else f"{self.hero.name} gives {target.name} {item.name.lower()}: {n} hit points", self.hero)

    def move_mark(self, use: dict, id_: str) -> None:
        """A mark whose bearer fell goes to someone else."""
        e = self.hero.effect(f"loose:{id_}")
        if not e:
            raise Cant("there is no free mark")
        target = self.targets_of(use, "enemy")[0]
        self.pay("bonus")
        self.hero.effects.remove(e)
        self.add_effect(target, e["carried"])
        self.say(f"{self.hero.name} moves {e['carried']['name'].lower()} to {target.name}", self.hero)

    # --- spells ---

    def take_slot(self, hero: Hero, level: int) -> None:
        hero.sheet.slots_used[level - 1] += 1
        self.eco["slot_cast"] = self.eco.get("slot_cast", 0)

    def payment(self, hero: Hero, known: Known, slot: int, ritual=False):
        """(level it is cast at, how to pay) or None. `slot` 0: the cheapest way that works."""
        spell = self.pack.spells[known.id]
        level = spell["level"]
        if level == 0:
            return 0, lambda: None
        if ritual and spell.get("ritual") and not self.fighting:
            return level, lambda: None
        if known.ritual_only:
            return None
        base = known.level or level
        if known.free and (slot in (0, base) or not known.slots):
            if known.free == "at_will":
                return base, lambda: None
            if hero.build.left(known.free):
                return base, lambda: hero.sheet.used.__setitem__(known.free, hero.sheet.used.get(known.free, 0) + 1)
        if not known.slots:
            return None
        ways = [slot] if slot else range(level, 10)
        for i in ways:
            if i >= level and hero.build.slots_left(i):
                def pay(i=i):
                    if self.eco.get("slot_cast") and self.active is hero and not self._reaction_time:
                        raise Cant("only one spell with a slot in a turn")
                    self.take_slot(hero, i)
                    self.eco["slot_cast"] = 1
                    if any(True for _ in hero.mods("spell_recall")) and i <= 4 and self.tape.d(4) == i:
                        hero.sheet.slots_used[i - 1] -= 1
                        self.say("The magic returns: the spell slot isn't used up", hero)
                return i, pay
        return None

    _reaction_time = False

    def use_spell(self, use: dict, id_: str) -> None:
        hero: Hero = self.hero
        known = hero.build.spells.get(id_)
        spell = self.pack.spells.get(id_)
        if not known or not spell:
            raise Cant("they don't know that spell")
        riders = self.riders(use, "cast")
        if hero.has("no_spells") and not (hero.form and hero.has("beast_spells")):
            silent = hero.effect("silence") and any(r["id"] == "subtle-spell" for r in riders)
            if not silent:
                raise Cant("they can't cast spells right now")
        if hero.clumsy:
            raise Cant(f"they are {hero.clumsy}")
        if spell.get("rider"):
            raise Cant("it is added to a hit: pick it together with an attack")
        if spell.get("on"):
            raise Cant("it is cast as a reaction, by itself when it helps")
        if spell.get("picks_spell") and use.get("spell") not in self.pack.spells:
            raise Cant("pick a spell first")
        for need in spell.get("needs", []):
            if why := self.lacks(need):
                raise Cant(why)
        ritual = bool(use.get("ritual")) or known.ritual_only
        paid = self.payment(hero, known, int(use.get("slot") or 0), ritual)
        if not paid:
            raise Cant("no spell slot left for it" if not known.ritual_only else "only as a ritual, outside a fight")
        level, pay = paid
        self.cast(hero, id_, level, known.ability, use, pay, riders, ritual)

    def cast(self, hero: Hero, id_: str, level: int, ability: str, use: dict, pay=None, riders=(), ritual=False, free_cost=False, thing: dict | None = None) -> None:
        """`thing`: the magic item it comes from, with difficulty and bonus of its own."""
        spell = self.pack.spells[id_]
        up = level - spell["level"]
        ctx = {"spell": spell, "spell_id": id_, "slot": level, "cast_ability": ability, "label": spell["name"], "use": use, "cast_marks": set(), "conc": bool(spell.get("concentration"))}
        for m in hero.mods("no_concentration"):
            if id_ in m["spells"]:
                ctx["conc"] = False
        cost = spell["cost"] if not ritual else "long"
        if thing:
            cost = thing["cost"]
            ctx |= {k: v for k, v in {"dc": thing.get("dc"), "spell_bonus": thing.get("attack")}.items() if v is not None}
            ctx["conc"] = ctx["conc"] and not thing.get("free_concentration")
        for r in riders:
            o = r["ops"][0]
            if r.get("needs_save") and not spell.get("save") and "save" not in str(spell.get("ops")):
                raise Cant(f"{r['name']} needs a spell with a saving throw")
            match o["op"]:
                case "quicken":
                    if cost != "action":
                        raise Cant("only a spell that takes an action can be quickened")
                    cost = "bonus"
                case "raise":
                    if not spell.get("more"):
                        raise Cant("only a spell that reaches one more creature with a higher slot can be twinned")
                    up += 1
                    ctx["slot"] = level + 1
                case "extend":
                    ctx["extend"] = True
                case "heighten":
                    ctx["heighten"] = True
                case "transmute":
                    if use.get("type") not in r["picks_type"]:
                        raise Cant("pick the new damage type first")
                    ctx["transmute"] = use["type"]
                case "overchannel":
                    if not 1 <= level <= r["max_slot"] or spell["school"] == "" or not spell.get("damage"):
                        raise Cant("only a damaging spell of level 1 to 5 can be overchanneled")
                    ctx["top"] = True
                case name:
                    ctx[name] = o
        ctx["up"] = up
        if spell.get("types"):
            ctx["dtype"] = use.get("type") if use.get("type") in spell["types"] else spell["types"][0]
        most = value(spell["max"], {"up": up, "slot": ctx["slot"]}) if spell.get("max") else 1 + up if spell.get("more") else 99
        if any(id_ in m["spells"] for m in hero.mods("extra_target")):
            most = 2
        kind = spell.get("target", "self") if spell.get("ops") else "none"
        if spell.get("more") and up and kind == "enemy":
            kind = "enemies"
        if any(id_ in m["spells"] for m in hero.mods("extra_target")):
            kind = {"ally": "allies", "enemy": "enemies"}.get(kind, kind)
        targets = [] if kind == "none" else [hero] if thing and thing.get("self") else self.targets_of(use, kind, most)
        if only := (thing or {}).get("only") or spell.get("only"):
            fit = [t for t in targets if t.kind in only]
            if not fit and targets:
                raise Cant(f"it only works on a {' or '.join(only)}")
            targets = fit
        if spell.get("price", 0) and not thing and not self.pay_material(spell):
            raise Cant(f"it needs {spell['material']}")
        if not free_cost:
            self.pay(cost)
        if pay:
            pay()
        for r in riders:
            self.pay_rider(hero, r)
        if "overchannel" in [r["id"] for r in riders]:
            times = hero.sheet.used.get("overchannel", 0)
            hero.sheet.used["overchannel"] = times + 1
            if times:
                n = self.throw(f"{(times + 1) * level}d12", {})
                hero.hp -= n
                self.say(f"Overchanneling costs {hero.name} {n} hit points", hero)
        if ctx["conc"]:
            self.drop_concentration(hero)
        how = f" (level {level})" if spell["level"] and level > spell["level"] else ""
        self.say(f"{hero.name} casts {spell['name']}{how}" + (" as a ritual" if ritual else "") + (f" from {hero.items[thing['item']].name}" if thing and thing.get("item") else ""), hero)
        if spell.get("ops"):
            self.do(spell["ops"], hero, targets, ctx)
        if spell["by"] != "app":
            about = " ".join(spell["text"].split())
            self.say(f"What {spell['name']} does: {about[:420].rsplit(' ', 1)[0]}", hero, story=True)
            if ctx["conc"] and not self.concentrating(hero):
                self.add_effect(hero, self.lasting(hero, {"id": id_, "name": spell["name"], "minutes": max(1, int(spell.get("minutes", 1)))}, ctx))
        if kind in ("enemy", "enemies") or any(o["op"] in ("damage", "spell_attack") for o in spell.get("ops", [])):
            self.break_on(hero, "attack")
        else:
            self.break_on(hero, "act")

    def pay_material(self, spell: dict) -> bool:
        """Costly components: in the pack by name, or bought from the purse when nobody noted them."""
        words = [w for w in spell["material"].casefold().replace(",", " ").split() if len(w) > 3]
        for key, item in self.hero.items.items():
            if any(w in item.name.casefold() for w in words[:4]) and "worth" not in item.name.casefold():
                if spell.get("consumed"):
                    self.spent_items.append(key)
                return True
        if self.purse >= spell["price"]:
            self.purse_spent += spell["price"]
            self.purse -= spell["price"]
            self.say(f"The components of {spell['name']} cost {spell['price']} coins", self.hero)
            return True
        return False

    purse = 0
    purse_spent = 0

    # --- the words of the rules pack ---

    def do(self, ops: list[dict], by: Body, targets: list[Body], ctx: dict) -> bool:
        """Carries out effects. True when something changed."""
        changed = False
        for o in ops:
            who = {"self": [by], "party": self.party if by.side == "party" else self.foes, "foes": self.others(by)}.get(o.get("target"), targets)
            if by.level < o.get("min_level", o.get("level", 1) if o["op"] == "sear" else 1):
                continue
            result = getattr(self, f"op_{o['op']}")(o, by, who, ctx)
            changed = changed or result is not False
        return changed

    def env(self, by: Body, ctx: dict, target: Body | None = None) -> dict:
        slot = ctx.get("slot", 0)
        return {**by.env(ability=ctx.get("cast_ability")), "slot": slot, "up": ctx.get("up", 0), **ctx.get("env", {}), "target_type": target.kind if target else ""}

    def lasting(self, by: Body, o: dict, ctx: dict, target: Body | None = None) -> dict:
        """The record of an effect that stays: who made it, what it changes and when it ends."""
        env = self.env(by, ctx)
        spell_id = ctx.get("spell_id", "")
        e = {"id": o.get("id") or "-".join(o.get("names", [])) or spell_id or ctx.get("label", "effect").lower(), "name": o.get("name") or ctx.get("label") or ", ".join(o.get("names", [])).capitalize(),
             "by": by.id, "conditions": list(o.get("names", [])), "mods": deepcopy(o.get("mods", [])), "env": {k: env[k] for k in ("slot", "up", "spell", "caster_spell", "level", "pb", "mark_die", "tier", "bardic_die") if k in env}}
        longer = 2 if ctx.get("extend") else 1
        minutes = o.get("minutes")
        if minutes is not None:
            e["until"] = self.now + value(minutes, env) * longer
        elif o.get("rounds") is not None:
            e["rounds"] = value(o["rounds"], env) * (longer if value(o["rounds"], env) >= 10 else 1)
            if not self.fighting:
                e["until"] = self.now + max(1, e.pop("rounds") // 10)
        if o.get("worn") and (ctx.get("act") or {}).get("item"):
            e["item"] = ctx["act"]["item"]  # ends when it is put away
        for k in ("repeat", "repeat_save", "breaks", "tick", "tick_at", "on_damage", "worse", "needs_successes", "needs_failures", "moves", "after", "fight", "limit", "needs_able"):
            if k in o:
                e[k] = deepcopy(o[k])
        if o.get("save"):
            e["save"] = o["save"]
        if o.get("save") or o.get("repeat_save") or o.get("tick") or o.get("repeat"):
            spec = o.get("repeat_save") or o.get("save") or {}
            e["dc"] = self.dc(spec.get("dc", "spell"), by, ctx) if spec or ctx.get("dc") or isinstance(by, Hero) else 10
            if isinstance(e.get("repeat"), str) and e["repeat"].count(":") == 2:
                e["dc"] = int(e["repeat"].split(":")[2])
        if ctx.get("conc"):
            e |= {"conc": True, "spell": spell_id}
        elif spell_id:
            e["spell"] = spell_id
        if ctx.get("dtype"):
            e["type"] = ctx["dtype"]
        if (ctx.get("use") or {}).get("ability"):
            e["ability"] = ctx["use"]["ability"]
        elif "ability_choice" in str(o.get("mods")):
            e["ability"] = "str"
        if ctx.get("cast_ability"):
            e["cast_ability"] = ctx["cast_ability"]
        return e

    def op_heal(self, o, by, targets, ctx):
        best = by.has("max_heal") or any(t.has("healed_max") for t in targets)
        done = False
        for t in targets:
            env = self.env(by, ctx, t)
            n = self.throw(o["value"], env, top=best)
            if ctx.get("spell") and ctx.get("slot"):
                n += sum(value(m["value"], env) for m in by.mods("heal_bonus"))
            got = self.heal(t, n, by)
            if got:
                done = True
                self.say(f"{t.name} regains {got} hit points", t, heal=got)
            if t is not by and ctx.get("spell") and ctx.get("slot") and isinstance(by, Hero) and got:
                self.trigger(by, "heal_other", None, ctx={"slot": ctx["slot"], "up": ctx.get("up", 0)})
        return done

    def op_temp(self, o, by, targets, ctx):
        done = False
        for t in targets:
            n = self.throw(o["value"], self.env(by, ctx, t), top=any(ctx.get("spell_id") in m["spells"] for m in by.mods("max_dice")))
            if n > t.temp:
                t.temp = n
                done = True
                if not ctx.get("quiet"):
                    self.say(f"{t.name} gains {n} temporary hit points", t)
        return done

    def table_dice(self, by: Body, ctx: dict) -> str:
        """The damage of a spell at this level, from the rules."""
        table = ctx["spell"]["damage"]["table"]
        level = ctx.get("slot", 0) if ctx["spell"]["level"] else by.level
        fits = [int(k) for k in table if int(k) <= max(level, min(int(x) for x in table))]
        return table[str(max(fits))]

    def op_damage(self, o, by, targets, ctx):
        """Damage without an attack roll, usually against a saving throw. Rolled once for everyone."""
        spell = ctx.get("spell")
        if o.get("unless"):
            targets = [t for t in targets if t.kind not in o["unless"]]
        targets = [t for t in targets if t.hp > 0]
        if not targets:
            return False
        env = self.env(by, ctx, targets[0])
        type_ = ctx.get("dtype", "") if o.get("type") == "choice" else o.get("type", "") or (spell or {}).get("damage", {}).get("type", "")
        if ctx.get("transmute") and type_ in ("acid", "cold", "fire", "lightning", "poison", "thunder"):
            type_ = ctx["transmute"]
        formula = self.table_dice(by, ctx) if o["value"] == "table" else o["value"]
        rolled: list = []
        parts = [[self._reroll(self.throw(formula, env, rolled, top=ctx.get("top", False)), rolled, by, ctx), type_ or "force"]]
        parts += [[self.throw(v, env, rolled, top=ctx.get("top", False)), t] for v, t in o.get("plus", [])]
        parts += self._spell_extra(by, targets[0], ctx, type_, rolled) if spell and not ctx.get("ticking") else []
        spec = o.get("save")
        for t in targets:
            mine, r = parts, None
            failed = True
            if spec:
                careful = ctx.get("careful") and t.side == by.side
                r = {"ok": True} if careful else self.save(t, spec, by, ctx)
                failed = not r["ok"]
                evades = spec["ability"] == "dex" and o.get("half") and t.has("evasion") and t.able
                if not failed:
                    mine = [[0 if evades or careful or not o.get("half") else n // 2, k] for n, k in parts]
                    if not o.get("half") and spell and spell["level"] == 0 and by.has("potent_cantrip"):
                        mine = [[n // 2, k] for n, k in parts]
                elif evades:
                    mine = [[n // 2, k] for n, k in parts]
            before = len(self.events)
            if isinstance(t, Hero) and not ctx.get("ticking"):
                for _, name, tr, paid in list(self._reactions(t, "hit")):
                    if tr["do"] == "half" and spec is None:
                        self._react(t, tr, paid)
                        mine = [[n // 2, k] for n, k in mine]
                        break
            dealt = self.deal(t, mine, by)
            kinds = ", ".join(dict.fromkeys(k for n, k in mine if n))
            what = ctx.get("label") or "it"
            text = (f"{what} deals {dealt} {kinds} damage to {t.name}" if dealt else f"{t.name} avoids {what}" if spec and not failed else f"{what} does nothing to {t.name}" + (f": {self.held}" if mine and self.held else ""))
            entry = {"text": text, "who": by.id, "side": by.side, "target": t.id, "damage": dealt, "damage_dice": rolled, **blows.weight(self, {"target": t.id, "damage": dealt})}
            if self.sums:
                entry["sums"], self.sums = " ".join(self.sums), []
            if r and "die" in r:
                entry["roll"] = r
            self.events.insert(before, entry)
            if isinstance(by, Hero) and spell and spell["level"] == 0 and dealt:
                self.trigger(by, "cantrip_hurt")
            if failed and t.hp > 0 and o.get("then"):
                self.do(o["then"], by, [t], {**{k: v for k, v in ctx.items() if k != "heighten"}, "dealt": dealt})
            elif failed and o.get("then") and any(x["op"] == "dust" for x in o["then"]):
                self.do(o["then"], by, [t], ctx)
            if dealt and isinstance(t, Hero) and t.hp > 0 and by.hp > 0 and by.side != t.side and not ctx.get("reaction") and not ctx.get("ticking"):
                self.answer_harm(t, by)
        return True

    def _reroll(self, total: int, rolled: list, by: Body, ctx: dict) -> int:
        """Empowered spell: the lowest dice are thrown again."""
        if o := ctx.pop("reroll_damage", None):
            count = value(o["count"], by.env())
            for i in sorted(range(len(rolled)), key=lambda i: rolled[i][1] / rolled[i][0])[:count]:
                sides, old = rolled[i]
                if old <= sides / 2:
                    rolled[i] = [sides, self.tape.d(sides)]
                    total += rolled[i][1] - old
        return total

    def _spell_extra(self, by: Body, target: Body, ctx: dict, type_: str, rolled: list) -> list:
        """What features add to the damage of a spell."""
        out = []
        base = {"on": "damage", "spell": ctx["spell"], "spell_id": ctx.get("spell_id"), "dtype": type_, "other": target}
        for m in list(self.mods(by, "damage", base)):
            if "weapon" in m:
                continue
            mark = f"damage:{m['_from']}"
            if m.get("per") == "cast":
                if mark in ctx.setdefault("cast_marks", set()):
                    continue
                ctx["cast_marks"].add(mark)
            out.append([self.throw(m["value"], self.env(by, ctx, target), rolled), type_])
        return out

    def op_spell_attack(self, o, by, targets, ctx):
        """A spell with an attack roll, or several of them."""
        spell = ctx.get("spell")
        env = self.env(by, ctx)
        dice = o["value"]
        if dice == "table":
            dice = self.table_dice(by, ctx)
        type_ = ctx.get("dtype", "") if o.get("type") == "choice" else o.get("type") or (spell or {}).get("damage", {}).get("type", "force")
        if ctx.get("transmute") and type_ in ("acid", "cold", "fire", "lightning", "poison", "thunder"):
            type_ = ctx["transmute"]
        w = Weapon(f"spell:{ctx.get('spell_id', '')}", ctx.get("label", "spell"), ctx.get("cast_ability") or getattr(getattr(by, "build", None), "casting", "") or "int", dice, type_, not o.get("melee"), kind="spell")
        if "spell_bonus" in ctx:
            w.bonus = ctx["spell_bonus"]
        for i in range(value(o.get("beams", "1"), env)):
            standing = [t for t in targets if t.hp > 0] or ([] if i == 0 else self.others(by))
            if not standing:
                break
            target = standing[i % len(standing)]
            self._beam(o, by, w, target, ctx)
        if o.get("leap") and ctx.pop("doubles", False) and (more := next((b for b in self.others(by) if b is not targets[0]), None)):
            self.say(f"The {w.name.lower()} leaps to {more.name}", by)
            self._beam(o, by, w, more, ctx)
        return True

    def _beam(self, o, by, w, target, ctx):
        spell = ctx.get("spell")
        inner = {**ctx, "miss_half": o.get("miss_half")}
        # Damage features for spells count here through the attack, as they have no weapon of their own.
        before = len(self.events)
        hit = self.attack(by, w, target, spell=spell, ctx=inner)
        blow = next((e for e in self.events[before:] if e.get("who") == by.id and e.get("roll")), None)
        if not hit and ctx.pop("reroll_miss", None):
            self.say("The spell seeks its target again", by)
            hit = self.attack(by, w, target, spell=spell, ctx=inner)
        rolled = [r for _, r in ((blow or {}).get("roll") or {}).get("damage_dice", [])]
        if len(rolled) != len(set(rolled)):
            ctx["doubles"] = True
        if hit and o.get("explode") and (extra := min(rolled.count(o["explode"]), max(0, by.env(ability=ctx.get("cast_ability"))["spell"]))):
            n = self.deal(target, [[self.throw(f"{extra}d{o['explode']}", {}), w.type]], by)
            self.say(f"The burst flares up for {n} more", by)
        if hit and o.get("then") and (target.hp > 0 or any(x["op"] == "drain" for x in o["then"])):
            self.do(o["then"], by, [target], {**ctx, "dealt": (blow or {}).get("damage", 0)})

    def op_condition(self, o, by, targets, ctx):
        """A condition or another state, with a save against it."""
        done = False
        for t in targets:
            if t.hp <= 0:
                continue
            names = [n for n in o.get("names", []) if n not in self.immune_to(t)]
            if o.get("names") and not names:
                self.say(f"{t.name} can't be {o['names'][0]}", t)
                continue
            if "unconscious" in (o.get("worse"), *names) and t.has("no_sleep") and ctx.get("spell_id") == "sleep":
                self.say(f"{t.name} can't be put to sleep", t)
                continue
            r = None
            if o.get("save") and not (t.side == by.side and t is not by and ctx.get("willing")):
                r = self.save(t, o["save"], by, ctx, vs=names)
                if o.get("hurt"):
                    self.op_damage({**o["hurt"], "value": o["hurt"]["value"]}, by, [t], {**ctx, "env": ctx.get("env", {})}) if not r["ok"] or o.get("half") else None
                if r["ok"]:
                    self.say(f"{t.name} withstands {ctx.get('label', 'it')}", t, r)
                    if o.get("success"):
                        self.do(o["success"], by, [t], ctx)
                    continue
            if t.hp <= 0:
                continue
            e = self.lasting(by, {**o, "names": names}, ctx, t)
            if o.get("extra"):
                e["mods"] += deepcopy(o["extra"])
            self.add_effect(t, e)
            done = True
            self.say(f"{t.name} is {', '.join(names) if names else e['name'].lower()}", t, r)
        return done

    def op_buff(self, o, by, targets, ctx):
        done = False
        for t in targets:
            r = None
            if o.get("save") and t.side != by.side:
                r = self.save(t, o["save"], by, ctx)
                if r["ok"]:
                    self.say(f"{t.name} withstands {ctx.get('label', 'it')}", t, r)
                    continue
            e = self.lasting(by, o, ctx, t)
            self.add_effect(t, e)
            for m in o.get("mods", []):
                if m["k"] == "score" and isinstance(t, Hero):  # counts from this moment
                    t.build.scores[m["ability"]] = max(t.build.scores[m["ability"]], m["value"])
            for n in {n for m in o["mods"] if m["k"] == "immune_condition" for n in m["names"]} if o.get("mods") else ():
                self.op_cure({"names": [n]}, by, [t], ctx)
            done = True
            if not ctx.get("quiet") and not (t is by and e["name"].casefold() == str(ctx.get("label", "")).casefold()):
                self.say(f"{e['name']} is on {t.name}" if t is not by else f"{t.name}: {e['name']}", t, r)
        return done

    def op_restore(self, o, by, targets, ctx):
        if not isinstance(by, Hero) or o["res"] not in by.build.pools:
            return False
        p, used = by.build.pools[o["res"]], by.sheet.used.get(o["res"], 0)
        amount = o["amount"]
        if isinstance(amount, str) and amount.startswith("to:"):
            new = min(used, max(0, p["max"] - int(amount[3:])))
        else:
            new = max(0, used - value(str(amount), by.env()))
        if new == used:
            return False
        by.sheet.used[o["res"]] = new
        self.say(f"{by.name} regains {p['name'].lower()} ({p['max'] - new} of {p['max']})", by)

    def op_cure(self, o, by, targets, ctx):
        done = False
        for t in targets:
            for name in o["names"]:
                hit = [e for e in t.effects if name in e.get("conditions", [])]
                noted = t.sheet.conditions if isinstance(t, Hero) else t.person.conditions if t.person else []
                for e in hit:
                    self.end(t, e, quiet=True)
                for c in [c for c in noted if c.strip().casefold() == name]:
                    noted.remove(c)
                    hit.append(c)
                if hit:
                    done = True
                    self.say(f"{t.name} is no longer {name}", t)
                    if o.get("one"):
                        break
        return done

    def op_attack(self, o, by, targets, ctx):
        """Attacks that come with an ability."""
        weapons = by.weapons()
        weapons = weapons if isinstance(weapons, dict) else {w.key: w for w in weapons}
        kind = o.get("with_")
        if kind == "unarmed":
            w = weapons.get("unarmed") or next(iter(weapons.values()))
        else:
            fits = [w for w in weapons.values() if not kind or w.is_a(kind)]
            held = [w for w in fits if w.pact or w.item in by.items and by.items[w.item].equipped] if isinstance(by, Hero) else fits
            asked = weapons.get(o.get("_item") or (ctx.get("use") or {}).get("weapon", ""))
            w = asked or (max(held or fits, key=lambda w: value(w.dice, by.env())) if fits else None)
        if not w:
            return False
        w = deepcopy(w)
        if o.get("ability") == "spell":
            w.ability, w.type = ctx.get("cast_ability") or w.ability, "radiant"
        riders = self.riders(ctx["use"], "attack") if ctx.get("use") and o.get("flurry") else []
        for _ in range(value(o["n"], self.env(by, ctx))):
            standing = [t for t in targets if t.hp > 0] or self.others(by)
            if not standing:
                break
            for r in riders:
                if r.get("flurry"):
                    r.pop("done", None)
            self.attack(by, w, standing[0], riders=riders, flurry=bool(o.get("flurry")), extra=o.get("extra", ""),
                        reacts=not ctx.get("reaction"), ctx={k: v for k, v in ctx.items() if k in ("spell_id", "cast_ability", "slot", "up")})

    def op_fact(self, o, by, targets, ctx):
        self.say(o["text"].replace("{me}", by.name).replace("{target}", targets[0].name if targets else "them"), by)

    def op_push(self, o, by, targets, ctx):
        for t in targets:
            r = self.save(t, o["save"], by, ctx) if o.get("save") else None
            self.say(f"{t.name} {'holds their ground' if r and r['ok'] else 'is pushed ' + str(o['feet']) + ' feet away'}", t, r)

    def op_dodge(self, o, by, targets, ctx):
        self.dodging.add(by.id)
        self.say(f"{by.name} is on guard", by)

    def op_hide(self, o, by, targets, ctx):
        dc = max([15, *(10 + sum(b["value"] for b in f.check_mod("Perception")[1]) for f in self.foes)]) if self.foes else 15
        r = self.check(by, "Stealth", dc, dis=["noisy armor"] if by.armor and by.armor["loud"] and not by.form and not by.has("quiet_armor") else [])
        if r["ok"]:
            self.add_effect(by, {"id": "hidden", "name": "Hidden", "by": by.id, "mods": [{"k": "attackers_dis"}], "breaks": "attack", **({"rounds": 100} if self.fighting else {"until": self.now + 10})})
        self.say(f"{by.name} {'hides' if r['ok'] else 'fails to hide'}", by, r)

    def op_stay_hidden(self, o, by, targets, ctx):
        if not by.effect("hidden"):
            self.add_effect(by, {"id": "hidden", "name": "Hidden", "by": by.id, "mods": [{"k": "attackers_dis"}], "breaks": "attack", "rounds": 100})
            self.say(f"{by.name} stays out of sight", by)

    def op_check(self, o, by, targets, ctx):
        dc = (ctx.get("use") or {}).get("dc", 15)
        r = self.check(by, o["skill"], dc)
        self.say(f"{by.name}: {o['skill']}, {r['outcome']}", by, r)

    def op_use_item(self, o, by, targets, ctx):
        self.use_item(ctx["use"], ctx["use"].get("item", ""), "free")

    def op_extra_action(self, o, by, targets, ctx):
        self.eco["action"] += 1

    def op_inspire(self, o, by, targets, ctx):
        if by.sheet.inspiration:
            return False
        by.sheet.inspiration = True
        self.say(f"{by.name} has heroic inspiration", by)

    def op_mastery(self, o, by, targets, ctx):
        return False  # read by the attack itself

    op_second_target = op_careful = op_mastery

    def op_end_effect(self, o, by, targets, ctx):
        done = False
        for t in targets:
            if e := t.effect(o["id"]):
                self.end(t, e, quiet=True)
                done = True
        return done

    def op_exhaustion(self, o, by, targets, ctx):
        done = False
        for t in targets:
            if not isinstance(t, Hero):
                continue
            by_ = -t.sheet.exhaustion if o["value"] == "none" else o["value"]
            if by_ and 0 <= t.sheet.exhaustion + by_ <= 6:
                t.sheet.exhaustion += by_
                done = True
                self.say(f"{t.name} is {'less' if by_ < 0 else 'more'} exhausted", t)
        return done

    # slots and points

    def op_gain_slot(self, o, by, targets, ctx):
        by.sheet.slots_used[o["level"] - 1] -= 1
        self.say(f"{by.name} has one more level {o['level']} spell slot", by)

    def op_slot_to_points(self, o, by, targets, ctx):
        by.sheet.used[o["res"]] = max(0, by.sheet.used.get(o["res"], 0) - ctx["slot"])
        self.say(f"{by.name} turns a spell slot into {ctx['slot']} sorcery points", by)

    def op_shape_to_slot(self, o, by, targets, ctx):
        """Two spell levels for every use of Wild shape given up; as many as fit the highest slot spent."""
        left = by.build.left("wild-shape")
        for level in range(by.build.max_slot, 1, -1):
            uses = (level + 1) // 2
            if uses <= left and level % 2 == 0 and by.sheet.slots_used[level - 1] > 0:
                by.sheet.used["wild-shape"] = by.sheet.used.get("wild-shape", 0) + level // 2
                by.sheet.slots_used[level - 1] -= 1
                self.say(f"{by.name} turns {level // 2} uses of Wild shape into a level {level} slot", by)
                return True
        raise Cant("no slot of an even level is spent that the uses left could pay for")

    def op_slots(self, o, by, targets, ctx):
        """A few spent slots come back; the highest that fit first."""
        room, got = value(o["levels"], by.env()), []
        for level in range(o["max"], 0, -1):
            while room >= level and by.sheet.slots_used[level - 1] > 0:
                by.sheet.slots_used[level - 1] -= 1
                room -= level
                got.append(level)
        if not got:
            return False
        self.say(f"{by.name} regains spell slots of level {', '.join(map(str, got))}", by)

    def op_pact_slots(self, o, by, targets, ctx):
        level = by.build.max_slot
        top = by.build.slots[level - 1]
        share = value(o["share"], by.env())
        back = min(by.sheet.slots_used[level - 1], top if share == 999 else (top + 1) // 2)
        by.sheet.slots_used[level - 1] -= back
        self.say(f"{by.name} regains {back} pact slots", by)

    def op_cast(self, o, by, targets, ctx):
        """Any spell of a list, without a slot."""
        use = ctx["use"]
        id_ = use["spell"]
        spell = self.pack.spells[id_]
        top = 9 if id_ == "wish" and by.has("intervention_wish") else o["max"]
        if spell["level"] > top or (o["list"] != "any" and o["list"] not in spell["classes"] and id_ != "wish") or spell.get("on") or spell.get("rider"):
            raise Cant(f"{spell['name']} can't be cast this way")
        self.cast(by, id_, max(spell["level"], min(top, spell["level"])), ctx.get("cast_ability") or by.build.casting or "cha", use, free_cost=True)

    def op_cast_known(self, o, by, targets, ctx):
        self.cast(by, o["spell"], self.pack.spells[o["spell"]]["level"], by.build.casting, ctx.get("use") or {}, free_cost=True)

    # healing from a pool

    def op_pool_heal(self, o, by, targets, ctx):
        t, left = targets[0], by.build.left(o["pool"])
        want = (ctx.get("use") or {}).get("amount") or t.max_hp - t.hp
        n = max(0, min(int(want), left, t.max_hp - t.hp))
        if not left:
            raise Cant("the pool is empty")
        if not n:
            raise Cant(f"{t.name} isn't hurt")
        by.sheet.used[o["pool"]] = by.sheet.used.get(o["pool"], 0) + n
        self.heal(t, n, by)
        self.say(f"{t.name} regains {n} hit points", t, heal=n)

    def op_pool_cure(self, o, by, targets, ctx):
        t = targets[0]
        names = o["names"] + (o["more"] if by.level >= o["more_level"] else [])
        have = [n for n in names if n in t.conditions][: by.build.left(o["pool"]) // o["cost"]]
        if not have:
            raise Cant("there is nothing it can cure")
        by.sheet.used[o["pool"]] = by.sheet.used.get(o["pool"], 0) + o["cost"] * len(have)
        self.op_cure({"names": have}, by, [t], ctx)

    def op_share_heal(self, o, by, targets, ctx):
        """Hit points handed out where they are needed most."""
        left = value(o["value"], self.env(by, ctx))
        for t in sorted(targets, key=lambda b: b.hp / b.max_hp):
            top = t.max_hp // 2 if o.get("cap") == "half" else t.max_hp
            n = min(left, max(0, top - t.hp))
            if n:
                left -= n
                self.heal(t, n, by)
                self.say(f"{t.name} regains {n} hit points", t, heal=n)

    def op_heal_best(self, o, by, targets, ctx):
        t = min(self.party, key=lambda b: b.hp / b.max_hp)
        return self.op_heal(o, by, [t], ctx)

    def op_hit_die_heal(self, o, by, targets, ctx):
        if by.sheet.hit_dice < 1 or by.hp >= by.max_hp:
            return False
        by.sheet.hit_dice -= 1
        n = self.heal(by, max(1, self.throw(f"1d{by.build.cls['hit_die']}", {}) + by.mod("con")))
        self.say(f"{by.name} drinks in life: {n} hit points", by, heal=n)

    def op_drain(self, o, by, targets, ctx):
        n = self.heal(by, ctx.get("dealt", 0) // 2)
        if n:
            self.say(f"{by.name} regains {n} hit points", by, heal=n)

    def op_raise_from_zero(self, o, by, targets, ctx):
        done = False
        for t in targets:
            if t.hp == 0:
                self.heal(t, o["hp"])
                done = True
                self.say(f"{t.name} comes back to their feet", t)
        return done

    def op_stabilize(self, o, by, targets, ctx):
        fallen = [b for b in self.party if b.hp == 0]
        for t in fallen[:1]:
            if isinstance(t, Hero):
                t.sheet.death_successes = t.sheet.death_failures = 0
            self.say(f"{t.name} is stable", t)

    def op_revive(self, o, by, targets, ctx):
        for t in targets:
            t.hp = t.max_hp if o["hp"] == "full" else int(o["hp"])
            if t.person:
                t.person.alive = True
            self.say(f"{t.name} lives again", t)
        if not targets:
            self.say("There is nobody dead here to bring back", by)

    def op_aid(self, o, by, targets, ctx):
        n = value(o["value"], self.env(by, ctx))
        for t in targets:
            self.add_effect(t, {**self.lasting(by, {"id": "aid", "name": "Aid", "minutes": o["minutes"]}, ctx), "mods": [{"k": "max_hp", "value": n}]})
            self.heal(t, n)
        self.say(f"{', '.join(t.name for t in targets)}: {n} more hit points", by)

    def op_feast(self, o, by, targets, ctx):
        n = self.throw("2d10", {})
        for t in targets:
            self.add_effect(t, {"id": "feast-hp", "name": "Well fed", "by": by.id, "until": self.now + 1440, "mods": [{"k": "max_hp", "value": n}]})
            self.heal(t, n)
        self.say(f"Everyone is fed and has {n} more hit points", by)

    def op_short_rest(self, o, by, targets, ctx):
        self.short_rest(by)

    def op_item(self, o, by, targets, ctx):
        self.items.append({"name": o["name"], "count": value(o["count"], by.env()), "description": o["text"]})
        self.say(f"{by.name} makes {o['name'].lower()}", by)

    # what stands beside them

    def op_grant(self, o, by, targets, ctx):
        """A spell that can be used again on later turns."""
        e = self.lasting(by, o, ctx)
        e["acts"] = deepcopy(o["acts"])
        if o.get("grows"):
            e["grows"], e["age"] = True, 0
        e["dc"] = self.dc("spell", by, ctx)
        self.add_effect(by, e)

    def op_zone(self, o, by, targets, ctx):
        e = self.lasting(by, o, ctx)
        side = self.party if o.get("who") == "party" else targets
        e |= {"zone": deepcopy(o["ops"]), "zone_on": [t.id for t in side], "dc": self.dc("spell", by, ctx)}
        if o.get("one"):
            e["zone_on"] = e["zone_on"][:1]
        self.add_effect(by, e)
        self.say(f"{e['name']} fills the place", by)
        if o.get("now"):
            self.do(o["ops"], by, [t for t in side if t.id in e["zone_on"]], ctx)

    def op_zone_mods(self, o, by, targets, ctx):
        for t in targets:
            self.add_effect(t, self.lasting(by, o, ctx))
        self.say(f"{ctx.get('label')} covers {', '.join(t.name for t in targets) or 'the place'}", by)
        if not targets:
            self.add_effect(by, {**self.lasting(by, {**o, "mods": []}, ctx)})

    def op_summon(self, o, by, targets, ctx):
        """Someone who fights on their side until the magic ends."""
        env = self.env(by, ctx)
        made = []
        ident = o.get("id") or ctx.get("spell_id") or "x"
        if o.get("random"):  # each one drawn is another one
            ident = f"{ident}-{by.sheet.used.get(next(iter(ctx['act']['spend'])), 0)}"
        for i in range(value(o.get("count", "1"), env)):
            if o.get("monsters"):
                id_ = (ctx.get("use") or {}).get("form") or o["monsters"][0]
                id_ = o["monsters"][self.tape.d(len(o["monsters"])) - 1] if o.get("random") else id_ if id_ in o["monsters"] else o["monsters"][0]
                m = self.pack.monsters[id_]
                stats = {"monster": id_, "hp": m["hp"], "max_hp": m["hp"], "defence": m["ac"], "level": 1, "attack": 0}
                name = m["name"]
            else:
                hp = value(o["hp"], env)
                attack = env["spell"] + by.pb
                rolled = o["damage"]
                stats = {"hp": hp, "max_hp": hp, "defence": value(o["ac"], env), "attack": attack, "level": max(1, by.level), "damage": show(rolled, env), "damage_type": o.get("type", "force"),
                         "attacks": max(1, value(o.get("multi", "1"), env)), "kind": o.get("kind", "construct")}
                name = o["name"]
            made.append({"id": f"summon-{ident}-{i}", "name": name + (f" {i + 1}" if value(o.get("count", "1"), env) > 1 else ""), "stats": stats})
        spell = ctx.get("spell") or {}
        e = self.lasting(by, {"id": f"summon-{ident}", "name": made[0]["name"].rstrip(" 1"), "minutes": o.get("minutes", int(spell.get("minutes", 60)) or 1440 * 365)}, ctx)
        e["summons"] = made
        self.add_effect(by, e)
        self.join_summons(by, e)
        self.say(f"{', '.join(x['name'] for x in made)} {'join' if len(made) > 1 else 'joins'} {by.name}", by)

    def join_summons(self, by: Body, e: dict) -> None:
        from ..rules import NpcStats
        for x in e["summons"]:
            if not self.body(x["id"]):
                # Already seated once in this turn, by the actions list: then these are numbers, not plain data.
                stats = x["stats"] if isinstance(x["stats"], NpcStats) else NpcStats(**x["stats"])
                c = Creature(x["id"], x["name"], stats, self.pack, side=by.side)
                x["stats"] = c.stats  # turned back into plain data at the end of the round
                self.bodies.append(c)

    def op_familiar(self, o, by, targets, ctx):
        form = (ctx.get("use") or {}).get("form", "")
        chain = next((g.node["familiar"] for g in by.build.grants if g.node.get("familiar")), [])
        m = self.pack.monsters.get(form)
        if not m or not (form in chain or (m["type"] == "beast" and m["cr"] == 0)):
            form = chain[0] if chain else "owl"
        e = self.lasting(by, {"id": "familiar", "name": f"Familiar ({self.pack.monsters[form]['name'].lower()})", "minutes": 1440 * 365}, {**ctx, "conc": False})
        e["familiar"] = form
        self.add_effect(by, e)
        self.say(f"A familiar appears: {self.pack.monsters[form]['name'].lower()}", by)

    def op_familiar_attack(self, o, by, targets, ctx):
        """The familiar strikes in the warlock's place, with the warlock's own save difficulty if they invested in it."""
        from ..rules import NpcStats
        form = by.effect("familiar")["familiar"]
        m = self.pack.monsters[form]
        body = Creature("familiar", f"{by.name}'s {m['name'].lower()}", NpcStats(monster=form, hp=m["hp"], max_hp=m["hp"], defence=m["ac"]), self.pack, side=by.side)
        weapons = body.weapons()
        if not weapons:
            raise Cant("this familiar can't attack")
        w = weapons[0]
        if o.get("type"):
            w.type = o["type"]
        self.attack(body, w, targets[0])

    # shapes

    def op_shape(self, o, by, targets, ctx):
        """Wild shape."""
        forms = next((g.picks.get("forms", []) for g in by.build.grants if g.path == "druid-wild-shape"), [])
        form = (ctx.get("use") or {}).get("form") or (max(forms, key=lambda f: self.pack.monsters[f]["cr"]) if forms else "wolf")
        if form not in forms:
            raise Cant("they don't know that form")
        env = by.env()
        m = self.pack.monsters[form]
        mods = [] if by.has("beast_spells") else [{"k": "no_spells"}]
        self.add_effect(by, {**self.lasting(by, {"id": "shape", "name": f"{m['name']} form", "minutes": o["minutes"], "mods": mods}, ctx), "form": form})
        by.temp = max(by.temp, value(o["temp"], env))
        self.say(f"{by.name} turns into a {m['name'].lower()}", by)

    def op_unshape(self, o, by, targets, ctx):
        for e in [e for e in by.effects if e.get("form")]:
            self.end(by, e, quiet=True)
        self.say(f"{by.name} takes their own shape again", by)

    def op_polymorph(self, o, by, targets, ctx):
        """Another creature's body, with its hit points as temporary ones. It ends when those are gone."""
        use = ctx.get("use") or {}
        _, _, top = (ctx.get("spell") or {}).get("picks_form", "").partition(":")
        for t in targets:
            if o.get("save") and t.side != by.side:
                r = self.save(t, o["save"], by, ctx)
                if r["ok"]:
                    self.say(f"{t.name} withstands the change", t, r)
                    continue
            limit = min(float(top or 99), t.info["cr"] if isinstance(t, Creature) and t.info else t.level)
            beasts_only = ctx.get("spell_id") in ("polymorph", "animal-shapes")
            legal = {k: m for k, m in self.pack.monsters.items() if m["cr"] <= limit and (m["type"] == "beast" or not beasts_only)}
            form = o.get("form") or use.get("form")
            if form not in legal:
                strong = max(legal, key=lambda k: (legal[k]["cr"], legal[k]["hp"]))
                form = ("sheep" if "sheep" in legal else min(legal, key=lambda k: (legal[k]["cr"], legal[k]["hp"]))) if t.side != by.side else strong
            m = self.pack.monsters[form]
            e = {**self.lasting(by, {"id": "polymorph", "name": f"{m['name']} form", "minutes": o["minutes"], "mods": [] if o.get("keep_mind") else [{"k": "no_spells"}]}, ctx), "form": form, "until_temp": True, "own_mind": True}
            self.add_effect(t, e)
            t.temp = m["hp"]
            self.say(f"{t.name} turns into a {m['name'].lower()}", t)

    # special spells

    def op_darts(self, o, by, targets, ctx):
        """Missiles that never miss, one after the other."""
        env = self.env(by, ctx)
        count = value(o["count"], env)
        wards = [t for t in targets if t.effect("shield")]
        alive = [t for t in targets if t not in wards]
        for t in wards:
            self.say(f"The shield stops the missiles aimed at {t.name}", t)
        rolled: list = []
        one = self.throw(o["value"], env, rolled) + sum(n for n, _ in self._spell_extra(by, targets[0], ctx, o["type"], rolled))
        hits: dict[str, int] = {}
        for i in range(count):
            standing = [t for t in alive if t.hp > 0]
            if not standing:
                break
            t = standing[i % len(standing)]
            hits[t.id] = hits.get(t.id, 0) + self.deal(t, [[one, o["type"]]], by)
        for id_, n in hits.items():
            self.say(f"{ctx['label']} hits {self.body(id_).name} for {n} {o['type']} damage", by, target=id_, damage=n)

    def op_option(self, o, by, targets, ctx):
        """A spell with several forms: the one picked, or the first."""
        picked = (ctx.get("use") or {}).get("option")
        name = picked if picked in o["options"] else next(iter(o["options"]))
        self.do(o["options"][name], by, targets, ctx)

    def op_images(self, o, by, targets, ctx):
        e = self.lasting(by, {"id": "mirror-image", "name": "Mirror image", "rounds": o["rounds"]}, ctx)
        self.add_effect(by, e | {"count": o["count"]})
        self.say(f"{o['count']} images of {by.name} appear", by)

    def op_bond(self, o, by, targets, ctx):
        self.add_effect(targets[0], self.lasting(by, {"id": "bond", "name": "Warding bond", "mods": o["mods"], "minutes": o["minutes"]}, ctx))
        self.say(f"{by.name} takes on part of what hurts {targets[0].name}", by)

    def op_dispel(self, o, by, targets, ctx):
        """Ends spells: up to the slot's level for sure, others against a check."""
        for t in targets if not o.get("all") else self.bodies:
            for e in list(t.effects):
                spell = self.pack.spells.get(e.get("spell") or "")
                if not spell or (e.get("by") == by.id and t.side == by.side and not o.get("all")):
                    continue
                level = e.get("env", {}).get("slot") or spell["level"]
                if level <= ctx.get("slot", 0) or o.get("all"):
                    self.end(t, e)
                    continue
                ability = ctx.get("cast_ability") or "int"
                r = self.d20(by, "check", ability, 10 + level, [{"name": SHORT[ability].capitalize(), "value": by.mod(ability)}], "Dispel magic")
                if r["ok"]:
                    self.end(t, e)

    def op_break_concentration(self, o, by, targets, ctx):
        for t in targets:
            if self.concentrating(t) and not self.save(t, {"ability": "con", "dc": "spell"}, by, ctx)["ok"]:
                self.drop_concentration(t)

    def op_self_save(self, o, by, targets, ctx):
        if any(ctx.get("spell_id") in m["spells"] for m in by.mods("auto_save")):
            return
        if not self.save(by, o["save"], None, ctx)["ok"]:
            self.do(o["fail"], by, [by], ctx)

    def op_dust(self, o, by, targets, ctx):
        for t in targets:
            if t.hp == 0:
                self.say(f"{t.name} crumbles to dust", t)

    def op_kill(self, o, by, targets, ctx):
        for t in targets:
            t.hp = 0
            self._drop(t, 0, by)

    def op_by_hp(self, o, by, targets, ctx):
        for t in targets:
            self.do(o["then"] if t.hp <= o["limit"] else o["otherwise"], by, [t], ctx)

    def op_divine_word(self, o, by, targets, ctx):
        for t in targets:
            r = self.save(t, o["save"], by, ctx)
            if r["ok"]:
                self.say(f"{t.name} withstands the word", t, r)
                continue
            for limit, names, minutes in ((20, None, 0), (30, ["blinded", "deafened", "stunned"], 60), (40, ["blinded", "deafened"], 10), (50, ["deafened"], 1)):
                if t.hp <= limit:
                    if names is None:
                        self.op_kill({}, by, [t], ctx)
                    else:
                        self.op_condition({"names": names, "minutes": minutes}, by, [t], ctx)
                    break

    def op_prismatic(self, o, by, targets, ctx):
        """Rays or layers of seven colors."""
        kinds = ["fire", "acid", "lightning", "poison", "cold"]
        for t in targets:
            rays = [1, 2, 3, 4, 5, 6, 7] if o.get("all") else [self.tape.d(8)]
            rays = [self.tape.d(7), self.tape.d(7)] if rays == [8] else rays
            for ray in rays:
                if t.hp <= 0:
                    break
                if ray <= 5:
                    self.op_damage({"op": "damage", "value": "12d6", "type": kinds[ray - 1], "save": o["save"], "half": True}, by, [t], {**ctx, "spell": None, "label": ctx["label"]})
                elif ray == 6:
                    self.op_condition({"names": ["restrained"], "save": o["save"], "rounds": 10, "repeat": "end", "repeat_save": {"ability": "con", "dc": "spell"}, "needs_successes": 3, "needs_failures": 3, "worse": "petrified"}, by, [t], ctx)
                else:
                    self.op_condition({"names": ["blinded"], "save": o["save"], "rounds": 1}, by, [t], ctx)

    def op_extra_turns(self, o, by, targets, ctx):
        n = self.throw(o["value"], {})
        self.eco["action"] += n
        self.eco["bonus"] += n
        self.say(f"Time stops: {by.name} has {n} turns to themselves", by)

    def op_sear(self, o, by, targets, ctx):
        turned = [t for t in targets if t.effect("turned")]
        if not turned:
            return False
        n = self.throw(o["value"], by.env())
        for t in turned:
            e = t.effect("turned")
            keep, e["breaks"] = e.get("breaks"), None
            dealt = self.deal(t, [[n, o["type"]]], by)
            e["breaks"] = keep
            self.say(f"The light sears {t.name} for {dealt}", by, target=t.id, damage=dealt)

    # --- resting ---

    def short_rest(self, hero: Hero, dice: int = 0) -> int:
        """Returns the hit points regained."""
        before = hero.hp
        for _ in range(min(dice, hero.sheet.hit_dice)):
            if hero.hp >= hero.max_hp:
                break
            hero.sheet.hit_dice -= 1
            die = hero.build.cls["hit_die"]
            self.heal(hero, max(1, (die if hero.has("hit_die_max") else self.tape.d(die)) + hero.mod("con")) * (2 if hero.has("hit_die_double") else 1))
        for id_, p in hero.build.pools.items():
            if p["short"]:
                hero.sheet.used[id_] = max(0, hero.sheet.used.get(id_, 0) - p["short"])
        if hero.build.pact:
            hero.sheet.slots_used = [min(0, n) for n in hero.sheet.slots_used]
        hero.sheet.used.pop("relentless-rage", None)
        self.trigger(hero, "short_rest")
        return hero.hp - before

    def long_rest(self, hero: Hero) -> int:
        before = hero.hp
        for e in list(hero.effects):
            if not (e.get("familiar") or (e.get("until") or 0) > self.now + 1440 * 7):
                hero.effects.remove(e)
        sheet = hero.sheet
        hero.hp, sheet.temp_hp, sheet.hit_dice = hero.max_hp, 0, sheet.level
        # Things regain their magic at dawn, not by their owner's sleep.
        sheet.used = {k: n for k, n in sheet.used.items() if (k.startswith("item:") or k in ("dawn", "clock")) and not hero.build.pools.get(k, {}).get("long")}
        sheet.slots_used = [0] * 9
        sheet.exhaustion = max(0, sheet.exhaustion - 1)
        sheet.death_failures = sheet.death_successes = 0
        self.trigger(hero, "long_rest")
        return hero.hp - before


def potion_of(pack, item) -> str:
    """The dice of a healing potion, by its name."""
    name = item.name.casefold()
    if not re.search(r"heal(?!th)|goodberr", name) or not any(w in name for w in ("potion", "elixir", "draught", "salve", "goodberr")):
        return ""
    potions = pack.info["potions"]
    return next((v for k, v in sorted(potions.items(), key=lambda p: -len(p[0])) if set(k.split()) <= set(name.replace("potions", "potion").split())), potions["potion of healing"])
