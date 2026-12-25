"""What the player's character can do in a turn under the Pathfinder rules: strikes, skills, special abilities, spells and things."""
import re

from .bodies import Body, Creature, Hero, Weapon, by_level, known, together
from .build import SKILLS, Casting, node_facts
from .table import ATTACKS, HOLDS, KEYS, LEVEL_DC, MANEUVERS, Cant, Table, cost_of, time_of

NAMES = {"trip": "trip", "grapple": "grab", "shove": "shove", "reposition": "move", "disarm": "disarm", "demoralize": "frighten", "feint": "fool", "bon-mot": "insult", "tumble-through": "tumble past"}


def by_rank(value, rank: int):
    """{"1": 1, "6": 2}: 1 from rank 1, 2 from rank 6."""
    return value if not isinstance(value, dict) else next((v for k, v in sorted(value.items(), key=lambda x: -int(x[0])) if rank >= int(k)), 0)


def steps(dice: str, more: str, times: int) -> str:
    """"6d6" raised twice by "2d6" is "10d6"."""
    if times <= 0 or not more:
        return dice
    a, b = re.fullmatch(r"(\d+)d(\d+)(.*)", dice), re.fullmatch(r"(\d+)d(\d+)(.*)", more)
    if a and b and a[2] == b[2]:
        flat = int(a[3] or 0) + int(b[3] or 0) * times
        return f"{int(a[1]) + int(b[1]) * times}d{a[2]}" + (f"{flat:+d}" if flat else "")
    if not b and more.lstrip("+").isdigit():
        return f"{dice}+{int(more) * times}" if dice != "0" else str(int(more) * times)
    return "+".join([dice, *[more] * times]) if not b else f"{dice}+{int(b[1]) * times}d{b[2]}" + (f"+{int(b[3]) * times}" if b[3] else "")


def heightened(spell: dict, rank: int) -> list[dict]:
    """The damage entries of a spell cast at `rank`."""
    at = {}
    for r, change in sorted(spell.get("at", {}).items(), key=lambda x: int(x[0])):
        if rank >= int(r):
            at |= change.get("damage") or {}
    up = spell.get("up") or {}
    times = (rank - spell["rank"]) // (up.get("every") or 1)
    out = []
    for key, d in (spell.get("damage") or {}).items():
        change = at.get(key)
        d = {**d, **({"dice": change} if isinstance(change, str) else change if isinstance(change, dict) else {})}
        dice = str(d.get("dice") or "0")
        out.append({**d, "dice": steps(dice, str((up.get("damage") or {}).get(key, "")), times)})
    return out


def how_many(spell: dict, rank: int) -> int:
    """How many creatures a spell can be aimed at. 99: everyone in the area."""
    if spell.get("area"):
        feet = max((int(n) for n in re.findall(r"(\d+)-foot", spell["area"])), default=20)
        return 2 if feet <= 5 else 3 if feet <= 15 and "cone" in spell["area"] or feet <= 10 else 99
    text = spell.get("target", "")
    for r, change in sorted(spell.get("at", {}).items(), key=lambda x: int(x[0])):
        if rank >= int(r) and change.get("target"):
            new = change["target"]
            text = new.get("value", text) if isinstance(new, dict) else str(new)
    words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10}
    numbers = [int(n) for n in re.findall(r"\b(\d+)\b", text)] + [n for w, n in words.items() if w in text]
    return max(numbers, default=99 if "creatures" in text else 1)


class Game(Table):
    """The table with everything a hero can do."""

    def use(self, use: dict) -> None:
        kind, _, rest = use["id"].partition(":")
        {"attack": self.use_attack, "basic": self.use_basic, "do": self.use_ability, "spell": self.use_spell, "item": self.use_item, "check": self.use_check}[kind](rest, use)

    # --- whom ---

    def aim(self, use: dict, side="foes", most=1) -> list[Body]:
        chosen = [b for t in use.get("targets", []) if (b := self.body(t)) and (b.hp > 0 or side == "party")]
        fitting = [b for b in chosen if b.side == side]
        if fitting:
            return fitting[:most] if most > 1 or side == "party" else fitting[:1]
        if side == "party":
            return [self.hero]
        if not self.foes:
            raise Cant("there is no enemy here")
        if self.last and self.last[1].hp > 0:
            return [self.last[1]]
        return [min(self.foes, key=lambda b: (b.hp, b.id))] if most == 1 else self.foes[:most]

    # --- strikes ---

    def weapon(self, key: str) -> Weapon:
        w = self.hero.weapons().get(key)
        if not w:
            raise Cant("that weapon isn't at hand")
        return w

    def use_attack(self, key: str, use: dict) -> None:
        w = self.weapon(key)
        times = max(1, min(3, int(use.get("times") or 1)))
        targets = self.aim(use, most=3)
        for i in range(max(times, len(targets))):
            foe = targets[i % len(targets)]
            if foe.hp <= 0:
                if not self.foes:
                    return
                foe = min(self.foes, key=lambda b: b.hp)
            if i and self.left < 1:
                return
            self.pay(1)
            if w.reload and f"loaded:{w.key}" in self.marks:
                self.pay(w.reload)
            self.strike(self.hero, foe, w, facts=self.situation(foe))
            self.marks.add(f"loaded:{w.key}")
            self.last = (w, foe)

    def situation(self, foe: Body) -> set[str]:
        """Options of the rules that are simply on whenever they fit."""
        hero, out = self.hero, set(self.pack.own.get("always", []))
        if "precision" in self.marks:
            out.discard("precision-hunters-edge")
        if (e := hero.effect("devised")) and e.get("to") == foe.id:
            out |= {"check:substitution:devise-a-stratagem", "target:mark:devise-a-stratagem"}
        return out

    def toggles(self, link: str, node: dict) -> set[str]:
        """The options a special strike switches on for itself."""
        out = {link.partition(":")[2]}
        for r in node.get("rules", []):
            if r["key"] == "RollOption" and r.get("toggleable"):
                name = str(r["option"])
                if name.endswith("-second"):
                    continue
                out |= {name, *(f"{name}:{s['value']}" for s in r.get("suboptions", [])[:1])}
        return out

    def special_strike(self, link: str, node: dict, use: dict) -> list[dict]:
        """Strikes made by a feat or feature, such as Double Slice, Flurry of Blows or a finisher."""
        hero, act = self.hero, node["act"]
        spec = act["strike"]
        if not self.foes:
            raise Cant("there is no enemy here")
        want = spec.get("with", "")
        ways = [w for w in hero.weapons().values() if (want != "melee" or not w.ranged) and (want != "ranged" or w.ranged) and (want != "unarmed" or w.category == "unarmed")]
        finisher = "finisher" in node.get("traits", [])
        if finisher:
            ways = [w for w in ways if (w.has("agile") or w.has("finesse")) and not w.ranged] or ways
        if not ways:
            raise Cant(f"it needs a {want or 'fitting'} weapon")
        chosen = next((w for w in ways if w.key == str(use.get("weapon", "")).removeprefix("attack:")), None) or next((w for w in ways if self.last and w.key == self.last[0].key), None)
        best = chosen or max(ways, key=lambda w: sum(p["value"] for p in hero.to_hit(w, set())) * 1.2 + self.average(hero, w))
        order = [best] * max(1, spec.get("count", 1))
        if len(order) > 1 and link in ("feat:double-slice", "feat:twin-takedown", "feat:twin-feint", "feat:dual-handed-assault"):
            others = [w for w in ways if w.item and w.item != best.item]
            if not others:
                raise Cant("it takes two melee weapons")
            order[1] = max(others, key=lambda w: w.has("agile"))
        start, out = self.struck, []
        target = self.aim(use)[0]
        spread = self.foes if spec.get("spread") else [target]
        for i, w in enumerate(order):
            if target.hp <= 0:
                left = [b for b in spread if b.hp > 0]
                if not left:
                    break
                target = left[0]
            elif spec.get("spread") and i:
                target = next((b for b in self.foes if b is not target), target)
            facts = self.toggles(link, node) | self.situation(target)
            extra = []
            if link == "feat:double-slice" and i and not w.has("agile"):
                facts.add("double-slice-second")
            elif spec.get("penalty") and link != "feat:double-slice":
                extra = [{"name": node["name"], "type": "untyped", "value": int(spec["penalty"])}]
            step = start if spec.get("same_penalty") else start + i if not (spec.get("counts", 1) > 1 and len(order) > 1) else start
            graze = 0
            if finisher and (n := hero.build.look("flags.system.swashbuckler.preciseStrike")) and link.endswith("confident-finisher"):
                graze = self.sum(f"{int(n)}d6")
            r = self.strike(hero, target, w, step=step, counts=0, facts=facts, extra=extra, note=node["name"].lower(), halves=graze)
            out.append(r)
            if r["hit"] and target.hp > 0:
                said = self.follow(hero, target, act, "hit", r["crit"])
                if said:
                    self.say(f"{target.name} is {said}", hero, target=target.id)
            self.last = (w, target)
        self.struck = start + max(spec.get("counts", 1), len(order))
        if finisher:
            hero.effects[:] = [e for e in hero.effects if e["id"] != "panache"]
        return out

    # --- things anyone can do ---

    def use_basic(self, what: str, use: dict) -> None:
        hero = self.hero
        match what:
            case "raise-shield":
                if not hero.shield or not hero.shield_left:
                    raise Cant("there is no whole shield at hand")
                self.pay(1)
                self.raise_shield(hero)
                self.say(f"{hero.name} raises the shield", hero)
            case "stand":
                self.pay(1)
                self.relieve(hero, "prone")
                self.say(f"{hero.name} gets up", hero)
            case "escape":
                held = next((e for e in hero.effects if set(e.get("cond", {})) & HOLDS), None)
                if not held:
                    raise Cant("nothing is holding on")
                self.pay(1)
                skill = max(("athletics", "acrobatics"), key=lambda s: sum(p["value"] for p in hero.stat(s)))
                by = self.body(held.get("by", ""))
                r = self.check(hero, "Escape", [*hero.stat(skill, {"action:escape"}), *self.attack_step()], by.dc("athletics") if by else 15, selectors={skill, "skill-check"}, facts={"action:escape"})
                self.struck += 1
                if r["ok"]:
                    hero.effects.remove(held)
                self.say(f"{hero.name} {'breaks free' if r['ok'] else 'stays held'}", hero, r)
            case "hide":
                self.pay(1)
                dc = max((b.dc("perception") for b in self.foes), default=15)
                r = self.check(hero, "Stealth", hero.stat("stealth", {"action:hide"}), dc, selectors={"stealth", "skill-check"}, facts={"action:hide"})
                if r["ok"]:
                    self.add(hero, {"id": "hidden", "name": "Hidden"}, hero, 1 if self.fighting else 100)
                self.say(f"{hero.name} {'slips out of sight' if r['ok'] else 'is still in plain view'}", hero, r)
            case "cover":
                self.pay(1)
                self.add(hero, {"id": "cover", "name": "In cover", "mods": [{"on": ["ac", "reflex"], "value": 2, "type": "circumstance"}]}, hero, 1, ends="start")
                self.say(f"{hero.name} takes cover", hero)
            case "move":
                self.pay(1)
                self.say(f"{hero.name} moves", hero)
            case "aid":
                self.pay(1)
                friend = next((b for b in self.aim(use, "party") if b is not hero), None) or next((b for b in self.party if b is not hero), None)
                if not friend:
                    raise Cant("there is nobody to help")
                self.add(friend, {"id": "aided", "name": f"{hero.name}'s help", "next": True, "value": 1 + (hero.level >= 7), "type": "circumstance", "quiet": True}, hero, 1)
                self.say(f"{hero.name} helps {friend.name}", hero, target=friend.id)
            case "retch":
                self.pay(1)
                r = self.save(hero, "fortitude", by_level(LEVEL_DC, hero.level), None)
                if r["ok"]:
                    self.relieve(hero, "sickened", 2 if r["crit"] else 1)
                self.say(f"{hero.name} {'feels better' if r['ok'] else 'still feels sick'}", hero, r)

    def attack_step(self) -> list[dict]:
        return [{"name": "Later attack", "value": -5 * min(2, self.struck)}] if self.struck else []

    def use_check(self, _: str, use: dict) -> None:
        """A skill the player needs for something else."""
        hero, name = self.hero, use.get("skill") or "Athletics"
        self.pay(1)
        key = name.casefold() if name.casefold() in SKILLS or name.casefold() in ("perception", "fortitude", "reflex", "will") else name
        parts = together([*hero.stat(key), *({**x, "type": "circumstance"} for x in use.get("extra", []))])
        r = self.check(hero, name, parts, int(use.get("dc") or 15), selectors={key, "skill-check"}, edge=use.get("edge") or "none")
        self.failed = not r["ok"]
        if r["ok"]:
            self.panache(key, r)
        lost = 0
        if not r["ok"] and use.get("harm"):
            lost = self.hurt(hero, [[self.sum(use["harm"]) * (2 if r["outcome"] == "critical failure" else 1), "bludgeoning", False]], None)
        self.say(f"{name}: {r['outcome']}", hero, r, damage=lost or None, target="player" if lost else None)

    # --- skills used against someone ---

    def maneuver(self, id_: str, node: dict, use: dict, pay=True) -> dict:
        hero = self.hero
        skill, against, effects = MANEUVERS[id_]
        foe = self.aim(use)[0]
        if id_ in ("demoralize", "bon-mot") and foe.has(f"tried:{id_}"):
            raise Cant(f"{foe.name} no longer falls for it")
        if pay:
            self.pay(1)
        self.tried = self.tried or foe.side == "foes"
        facts = {f"action:{id_}", *self.facts_about(hero, foe)}
        attack = id_ in ATTACKS
        parts = [*hero.stat(skill, facts), *(self.attack_step() if attack else [])]
        dc = foe.dc(against)
        if isinstance(foe, Creature) and foe.immune_text(set(node.get("traits", []))):
            self.say(f"{hero.name} tries to {NAMES[id_]} {foe.name}, who is immune to it", hero, target=foe.id)
            return {"ok": False, "outcome": "failure"}
        r = self.check(hero, f"{node['name']} ({skill.capitalize()})", parts, dc, selectors={skill, "skill-check", "check", *(["attack", "attack-roll"] if attack else [])}, facts=facts)
        if attack:
            self.struck += 1
            self.engaged.setdefault(foe.id, set()).add(hero.id)
        words = []
        for who, name, value, rounds in effects.get(KEYS[r["outcome"]], []):
            target = foe if who == "them" else hero
            if word := self.afflict(target, name, value, hero if who == "them" else foe, rounds if rounds is not None or name in ("prone", "frightened") else 1):
                words.append(f"{target.name} is {word}")
        if id_ == "trip" and r["crit"]:
            words.append(f"the fall costs {self.hurt(foe, [[self.tape.d(6), 'bludgeoning', False]], hero)}")
        if id_ == "grapple" and r["ok"] and "feat:crushing-grab" in hero.build.facts:
            words.append(f"the grip costs {self.hurt(foe, [[hero.attributes['str'], 'bludgeoning', False]], hero)}")
        if id_ in ("demoralize", "bon-mot"):
            self.add(foe, {"id": f"tried:{id_}", "name": "Wise to it", "quiet": True, "fight": True, "hidden": True}, hero)
        done = "manages to" if r["ok"] else "fails to"
        self.say(f"{hero.name} {done} {NAMES[id_]} {foe.name}" + (f": {', '.join(words)}" if words else ""), hero, r, target=foe.id, down=foe.id if foe.hp == 0 else None)
        if r["ok"]:
            self.panache(id_, r)
        return r

    def panache(self, how: str, r: dict) -> None:
        """A swashbuckler's flair, from daring deeds."""
        hero = self.hero
        if hero.sheet.class_id != "swashbuckler" or not self.fighting or hero.has("panache"):
            return
        style = next((g.id.partition(":")[2] for g in hero.build.grants if "swashbuckler-style" in g.node.get("tags", [])), "")
        if how in {"tumble-through", *self.pack.own.get("bravado", {}).get(style, [])}:
            self.add(hero, {"id": "panache", "name": "Panache", "mods": [{"on": ["speed"], "value": 5, "type": "status"}], "fight": True}, hero)
            self.say(f"{hero.name} gains panache", hero)

    # --- abilities ---

    def blocked(self, link: str, node: dict) -> str:
        """Why an ability can't be used now, or nothing."""
        hero, act, traits = self.hero, node.get("act") or {}, node.get("traits", [])
        if limit := act.get("frequency"):
            n, per = limit
            if hero.sheet.used.get(self.count_key(link, per), 0) >= n and per not in ("round", "turn") or f"used:{link}" in self.marks:
                return f"used up for this {per}" if per != "10 minutes" else "used up; ready after a rest"
        if "flourish" in traits and "flourish" in self.marks:
            return "only one flourish a turn"
        if "press" in traits and not self.struck and self.fighting and self.active is hero and self.left < 3:
            return "only after another attack in the same turn"
        if "rage" in traits and link != "action:rage" and not hero.has("rage"):
            return "only while raging"
        if "finisher" in traits and not hero.has("panache"):
            return "needs panache first"
        if link == "action:rage" and (hero.has("rage") or hero.cond("fatigued")):
            return "already raging" if hero.has("rage") else "too tired"
        if link == "action:raise-a-shield" and not hero.shield:
            return "no shield at hand"
        if link == "action:spellstrike" and hero.sheet.used.get("spellstrike"):
            return "has to be recharged first"
        return ""

    def count_key(self, link: str, per: str) -> str:
        return f"{'day' if 'day' in per or 'hour' in per and '1' not in per and per != 'hour' else 'hour'}:{link}"

    def use_ability(self, link: str, use: dict) -> None:
        hero = self.hero
        node = self.pack.get(link)
        if not node or not any(g.id == link for g in hero.build.grants) and link not in self.pack.own.get("skill_actions", []):
            raise Cant("they don't have that")
        act = node.get("act") or {}
        if why := self.blocked(link, node):
            raise Cant(why)
        id_ = link.partition(":")[2]
        if "press" in node.get("traits", []) and not self.struck and self.fighting:
            raise Cant("only after another attack in the same turn")
        special = getattr(self, f"special_{id_.replace('-', '_')}", None)
        cost = self.pack.own.get("costs", {}).get(id_) or cost_of(act.get("cost"))
        if id_ in MANEUVERS:
            self.maneuver(id_, node, use)
        else:
            self.pay(cost)
            if special:
                special(link, node, use)
            elif state := self.pack.own.get("states", {}).get(id_):
                self.enter(link, node, state, use)
            elif act.get("strike"):
                self.special_strike(link, node, use)
            else:
                self.resolve_act(link, node, act, use)
        if limit := act.get("frequency"):
            if limit[1] in ("round", "turn"):
                self.marks.add(f"used:{link}")
            else:
                key = self.count_key(link, limit[1])
                hero.sheet.used[key] = hero.sheet.used.get(key, 0) + 1
        if "flourish" in node.get("traits", []):
            self.marks.add("flourish")

    def resolve_act(self, link: str, node: dict, act: dict, use: dict) -> None:
        hero, look = self.hero, self.hero.build.look
        healing = [f for f, k, *_ in act.get("damage", []) if k == "healing"] if act.get("heals") else []
        check = (act.get("check") or {}).get("stat")
        if "stance" in node.get("traits", []):
            return self.enter(link, node, {}, use)
        if healing:
            friend = self.aim(use, "party")[0]
            got = self.heal(friend, self.sum(healing[0], look), hero)
            self.say(f"{hero.name} uses {node['name']}: {friend.name} regains {got} hit points", hero, heal=got, target=friend.id)
        elif check in ("fortitude", "reflex", "will") and (act.get("damage") or act.get("degrees") or act.get("conditions")):
            many = act.get("area") or re.search(r"\b(each|all) (creature|enem|foe)", node.get("text", ""))
            self.power(hero, {**act, "name": node["name"], "traits": node.get("traits", [])}, self.aim(use, most=99 if many else 1) if not many else self.foes or self.aim(use), dc=(act["check"].get("dc") if isinstance(act["check"].get("dc"), int) else None),
                       damage=[[self.filled(f), k, *r] for f, k, *r in act.get("damage", []) if k != "healing"])
        elif act.get("damage") and self.foes:
            foe = self.aim(use)[0]
            lost = self.hurt(foe, [[self.sum(f, look), k, False] for f, k, *_ in act["damage"]], hero)
            self.say(f"{hero.name} uses {node['name']} on {foe.name} for {lost}", hero, damage=lost, target=foe.id, down=foe.id if foe.hp == 0 else None)
        else:
            who = [b.name for t in use.get("targets", []) if (b := self.body(t)) and b is not hero]
            self.say(f"{hero.name} uses {node['name']}" + (f" on {', '.join(who)}" if who else "") + f" ({brief(node['text'])})", hero, story=True)

    def filled(self, formula: str) -> str:
        return str(formula)

    def enter(self, link: str, node: dict, state: dict, use: dict) -> None:
        """A lasting state, such as a rage, a stance or a mark on an enemy."""
        hero, id_ = self.hero, link.partition(":")[2]
        stance = "stance" in node.get("traits", [])
        if stance:
            if not self.fighting:
                raise Cant("a stance is for a fight")
            hero.effects[:] = [e for e in hero.effects if not e.get("stance")]
        value = lambda v: int(hero.build.value(v) or 0) if isinstance(v, str) else v  # noqa: E731
        target = hero if state.get("who", "me") == "me" else self.aim(use)[0]
        e = {"id": state.get("id", id_), "name": state.get("name", node["name"]), "mods": [{**m, "value": value(m["value"])} for m in state.get("mods", [])], "facts": [f"self:effect:{id_}", *state.get("facts", [])]}
        if state.get("resist"):
            e["resist"] = [[k, value(n)] for k, n in state["resist"]]
        if stance:
            e["stance"] = True
        if state.get("fight", stance):
            e["fight"] = True
        self.add(target, e, hero, state.get("rounds"))
        if state.get("temp"):
            self.gain_temp(hero, value(state["temp"]))
        for name, n in state.get("cond", {}).items():
            self.afflict(target, name, n, hero, state.get("rounds"))
        self.say(f"{hero.name} {state.get('say', 'uses ' + node['name'])}" + (f" on {target.name}" if target is not hero else "") + (f" ({state['tell']})" if state.get("tell") else ""), hero, target=target.id if target is not hero else None)

    # --- abilities with a rule of their own ---

    def special_flurry_of_blows(self, link, node, use) -> None:
        self.special_strike(link, node, use)

    def special_devise_a_stratagem(self, link, node, use) -> None:
        foe = self.aim(use)[0]
        self.add(self.hero, {"id": "devised", "name": f"Stratagem against {foe.name}", "to": foe.id, "quiet": True}, self.hero, 0)
        self.say(f"{self.hero.name} reads {foe.name}'s weak points", self.hero, target=foe.id)

    def special_overdrive(self, link, node, use) -> None:
        hero = self.hero
        r = self.check(hero, "Crafting", hero.stat("crafting"), by_level(LEVEL_DC, hero.level), selectors={"crafting", "skill-check"})
        gain = hero.attributes["int"] if r["crit"] else hero.attributes["int"] // 2 if r["ok"] else 0
        if gain:
            self.add(hero, {"id": "overdrive", "name": "Overdrive", "mods": [{"on": ["strike-damage"], "value": gain, "type": "untyped"}], "facts": [f"self:effect:overdrive-{'critical-' if r['crit'] else ''}success"]}, hero, 10)
        elif r["outcome"] == "critical failure":
            self.hurt(hero, [[hero.level, "fire", False]], None)
        self.say(f"{hero.name}'s gear {'roars into overdrive' if gain else 'only sputters'}", hero, r)

    def special_exploit_vulnerability(self, link, node, use) -> None:
        hero, foe = self.hero, self.aim(use)[0]
        parts = [{"name": "Charisma", "value": hero.attributes["cha"]}, {"name": "Esoteric Lore", "value": hero.prof(max(1, hero.ranks["class"], 1 + (hero.level >= 3) + (hero.level >= 7) + (hero.level >= 15)))}]
        r = self.check(hero, "Esoteric Lore", parts, by_level(LEVEL_DC, foe.level), selectors={"skill-check"})
        if r["outcome"] != "critical failure":
            weak = max([2 + hero.level // 2, *([n for _, n in foe.resists("Weakness")] if r["ok"] else [])])
            for b in self.foes:
                b.effects[:] = [e for e in b.effects if e["id"] != "exploited"]
            self.add(foe, {"id": "exploited", "name": "Weak point found", "fight": True}, hero)
            self.add(hero, {"id": "esoterica", "name": f"Exploits {foe.name}", "mods": [{"on": ["strike-damage"], "value": weak, "type": "untyped", "when": ["target:mark:exploited"]}], "fight": True, "facts": ["self:effect:exploit-vulnerability"]}, hero)
        self.say(f"{hero.name} {'finds what can harm' if r['ok'] else 'makes do with a guess about'} {foe.name}", hero, r, target=foe.id)

    def special_taunt(self, link, node, use) -> None:
        foe = self.aim(use)[0]
        self.add(foe, {"id": "taunted", "name": "Taunted", "fight": True}, self.hero, 1)
        self.say(f"{self.hero.name} taunts {foe.name}", self.hero, target=foe.id)

    def special_battle_medicine(self, link, node, use) -> None:
        hero, friend = self.hero, self.aim(use, "party")[0]
        key = f"day:battle-medicine:{friend.id}"
        if hero.sheet.used.get(key):
            raise Cant(f"{friend.name} has already been patched up today")
        rank = hero.ranks["medicine"]
        dc, more = max(((d, m) for at, d, m in ((1, 15, 0), (2, 20, 10), (3, 30, 30), (4, 40, 50)) if rank >= at and sum(p["value"] for p in hero.stat("medicine")) + 11 >= d), default=(15, 0))
        r = self.check(hero, "Medicine", hero.stat("medicine", {"action:treat-wounds"}), dc, selectors={"medicine", "skill-check"})
        hero.sheet.used[key] = 1
        got = self.heal(friend, self.sum("4d8" if r["crit"] else "2d8") + more, hero) if r["ok"] else 0
        lost = self.hurt(friend, [[self.tape.d(8), "slashing", False]], None) if r["outcome"] == "critical failure" else 0
        self.say(f"{hero.name} patches up {friend.name}: {got} hit points" if got else f"{hero.name} can't do more for {friend.name}'s wounds", hero, r, heal=got or None, damage=lost or None, target=friend.id)

    def special_treat_wounds(self, link, node, use) -> None:
        if self.fighting:
            raise Cant("it takes too long for a fight")
        self.special_battle_medicine("feat:battle-medicine", node, use)

    def special_raise_a_shield(self, link, node, use) -> None:
        self.raise_shield(self.hero)
        self.say(f"{self.hero.name} raises the shield", self.hero)

    def special_vicious_swing(self, link, node, use) -> None:
        self.special_strike(link, node, use)

    def special_twin_feint(self, link, node, use) -> None:
        foe = self.aim(use)[0]
        self.add(foe, {"id": "exposed", "name": "Off balance", "to": "player", "quiet": True}, self.hero, 0)
        self.special_strike(link, node, use)

    def special_slam_down(self, link, node, use) -> None:
        got = self.special_strike(link, node, use)
        if got and got[0]["hit"] and self.last[1].hp > 0:
            self.maneuver("trip", self.pack.actions["trip"], {"targets": [self.last[1].id]}, pay=False)

    def special_spellstrike(self, link, node, use) -> None:
        """A strike that carries a spell. The spell is chosen in the window, or the best attack cantrip is taken."""
        hero = self.hero
        id_ = str(use.get("spell") or "").removeprefix("spell:") or self.strike_spell()
        spell = self.pack.spells.get(id_)
        found = next(((c, r) for c in hero.build.castings for r in range(10, -1, -1) if id_ in c.known.get(r, []) and (r == 0 or self.slot_left(c, r, id_))), None)
        if not spell or not found or not ("attack" in spell["traits"] or spell.get("save")):
            raise Cant("there is no fitting spell")
        ways = [w for w in hero.weapons().values() if not w.ranged]
        w = next((x for x in ways if x.key == str(use.get("weapon", "")).removeprefix("attack:")), None) or max(ways, key=lambda x: self.average(hero, x))
        foe = self.aim(use)[0]
        casting, at = found
        if at:
            self.spend_slot(casting, at, id_)
        rank = at or (hero.level + 1) // 2
        r = self.strike(hero, foe, w, counts=2, facts=self.situation(foe), note=f"spellstrike with {spell['name']}")
        hero.sheet.used["spellstrike"] = 1
        self.last = (w, foe)
        if r["hit"] and foe.hp > 0:
            if "attack" in spell["traits"]:
                self.spell_damage(hero, id_, spell, rank, foe, 2 if r["crit"] else 1, None, casting)
            else:
                self.resolve_spell(hero, id_, spell, rank, [foe], casting)
        elif not r["hit"]:
            self.say(f"The {spell['name']} in the blow is lost", hero)

    def strike_spell(self) -> str:
        ways = [s for c in self.hero.build.castings for s in c.known.get(0, []) if self.pack.spells[s].get("damage") and ("attack" in self.pack.spells[s]["traits"] or self.pack.spells[s].get("save"))]
        return next((s for s in ways if "attack" in self.pack.spells[s]["traits"]), ways[0] if ways else "")

    def special_recharge_spellstrike(self, link, node, use) -> None:
        self.hero.sheet.used.pop("spellstrike", None)
        self.say(f"{self.hero.name} gathers power for another spellstrike", self.hero)

    def special_recall_knowledge(self, link, node, use) -> None:
        hero, foe = self.hero, self.aim(use)[0]
        skills = {"undead": "religion", "fiend": "religion", "celestial": "religion", "spirit": "occultism", "aberration": "occultism", "ooze": "occultism", "animal": "nature", "beast": "nature", "fey": "nature", "plant": "nature", "elemental": "arcana", "dragon": "arcana", "construct": "arcana"}
        skill = next((s for t, s in skills.items() if t in foe.traits), "society")
        r = self.check(hero, skill.capitalize(), hero.stat(skill, {"action:recall-knowledge"}), by_level(LEVEL_DC, foe.level), selectors={skill, "skill-check"}, facts={"action:recall-knowledge"})
        text = ""
        if r["ok"]:
            saves = {s: foe.dc(s) for s in ("fortitude", "reflex", "will")}
            bits = [f"weakest at {min(saves, key=saves.get)}", *([f"weak to {', '.join(k for k, _ in foe.resists('Weakness'))}"] if foe.resists("Weakness") else []), *([f"resists {', '.join(k for k, _ in foe.resists())}"] if foe.resists() else []), *([f"immune to {', '.join(sorted(foe.immune))}"] if isinstance(foe, Creature) and foe.immune else [])]
            text = "; ".join(bits)
            self.add(foe, {"id": "known", "name": "Known", "facts": [], "lore": text, "quiet": True, "hidden": True}, hero)
        self.say(f"{hero.name} {'remembers about ' + foe.name + ': ' + text if r['ok'] else "can't recall anything useful about " + foe.name}", hero, r)

    # --- magic ---

    def slot_left(self, c: Casting, rank: int, spell: str) -> int:
        used = self.hero.sheet.used
        if c.how == "prepared":
            return c.known.get(rank, []).count(spell) - used.get(f"slot:{c.id}:{rank}:{spell}", 0)
        return c.slots[rank] - used.get(f"slot:{c.id}:{rank}", 0)

    def spend_slot(self, c: Casting, rank: int, spell: str) -> None:
        key = f"slot:{c.id}:{rank}:{spell}" if c.how == "prepared" else f"slot:{c.id}:{rank}"
        self.hero.sheet.used[key] = self.hero.sheet.used.get(key, 0) + 1

    def font_left(self) -> int:
        hero = self.hero
        if hero.sheet.class_id != "cleric":
            return 0
        return (6 if hero.level >= 15 else 5 if hero.level >= 5 else 4) - hero.sheet.used.get("font", 0)

    def font_spell(self) -> str:
        return next((str(v) for g in self.hero.build.grants if g.id == "feature:divine-font" for v in g.picks.values()), "heal")

    def ways_to_cast(self, id_: str) -> list[tuple[Casting | None, int, str]]:
        """(casting, rank, what pays for it), cheapest first."""
        hero, out = self.hero, []
        spell = self.pack.spells[id_]
        half = (hero.level + 1) // 2
        if id_ in hero.build.focus:
            if "cantrip" in spell["traits"]:
                out.append((None, half, "free"))
            elif hero.sheet.used.get("focus", 0) < hero.build.focus_points:
                out.append((None, half, "focus"))
        for c in hero.build.castings:
            if id_ in c.known.get(0, []):
                out.append((c, half, "free"))
            for r in range(1, 11):
                if id_ in c.known.get(r, []) and self.slot_left(c, r, id_) > 0:
                    out.append((c, r, "slot"))
                elif c.how == "spontaneous" and id_ in hero.build.signature and r >= spell["rank"] and c.slots[r] and self.slot_left(c, r, id_) > 0:
                    out.append((c, r, "slot"))
        if id_ == self.font_spell() and self.font_left() > 0 and hero.build.castings:
            out.insert(0, (hero.build.castings[0], half, "font"))
        return out

    def use_spell(self, id_: str, use: dict) -> None:
        hero = self.hero
        spell = self.pack.spells.get(id_)
        if not spell:
            raise Cant("they don't know that spell")
        ways = self.ways_to_cast(id_)
        want = int(use.get("slot") or 0)
        if not ways:
            raise Cant(f"no spell slot left for {spell['name']}" if id_ in hero.build.focus or any(id_ in v for c in hero.build.castings for v in c.known.values()) else f"{spell['name']} isn't ready")
        casting, rank, paid = next((w for w in ways if w[1] == want), None) or (ways[0] if not want else min(ways, key=lambda w: (w[1] < want, abs(w[1] - want))))
        text = str(spell["time"])
        cost = cost_of(text)
        if " to " in text or " or " in text:
            low, high = int(text[0]), int(text[-1]) if text[-1].isdigit() else 3
            cost = min(high, max(low, int(use.get("actions") or 2)))
            if self.fighting:
                cost = max(low, min(cost, self.left))
        if hero.has("rage") and "concentrate" in spell["traits"] and "feat:moment-of-clarity" not in hero.build.facts:
            raise Cant("rage leaves no room for spells")
        self.pay(cost)
        if (dull := hero.cond("stupefied")) and self.fighting:
            die, ok = self.flat_check(5 + dull)
            if not ok:
                self.pay_for(casting, rank, paid, id_)
                self.say(f"{hero.name}'s {spell['name']} slips away ({die} against {5 + dull})", hero)
                return
        self.pay_for(casting, rank, paid, id_)
        if "manipulate" in spell["traits"]:
            self.opening(hero, "casts a spell")
            if hero.hp <= 0:
                return
        self.resolve_spell(hero, id_, spell, rank, self.spell_targets(spell, id_, rank, cost, use), casting, cost)

    def pay_for(self, casting, rank: int, paid: str, id_: str) -> None:
        used = self.hero.sheet.used
        if paid == "slot":
            self.spend_slot(casting, rank, id_)
        elif paid in ("focus", "font"):
            used[paid] = used.get(paid, 0) + 1

    def spell_targets(self, spell: dict, id_: str, rank: int, cost: int, use: dict) -> list[Body]:
        kind = spell_kind(self.pack, id_)
        if kind == "enemy":
            most = how_many(spell, rank)
            if id_ == "blazing-bolt":
                most = cost
            if id_ in ("force-barrage", "magic-missile"):
                most = cost * (1 + (rank - 1) // 2)
            return self.aim(use, most=most) if use.get("targets") or most == 1 else (self.foes or self.aim(use))[:most]
        if kind == "party":
            return self.party
        if kind == "ally":
            chosen = [b for t in use.get("targets", []) if (b := self.body(t))]
            if chosen and chosen[0].side == "foes" and "heal" in id_ and "undead" in chosen[0].traits:
                return chosen[:1]
            return self.party if id_ in ("heal", "harm") and cost == 3 else self.aim(use, "party", how_many(spell, rank))
        return [self.hero]

    def spell_damage(self, by: Body, id_: str, spell: dict, rank: int, target: Body, share: float, rolled: list | None, casting=None, facts=frozenset()) -> int:
        parts = rolled if rolled is not None else self.roll_spell(by, id_, spell, rank, casting)[0]
        lost = self.hurt(target, [[int(n * share), k, False] for n, k in parts], by, crit=share > 1)
        self.say(f"{spell['name']} strikes {target.name} for {lost}{', who goes down' if target.hp == 0 and not target.is_hero else ''}", by, damage=lost, target=target.id, down=target.id if target.hp == 0 else None)
        return lost

    def roll_spell(self, by: Body, id_: str, spell: dict, rank: int, casting=None) -> tuple[list, list, int]:
        """(damage by type, lasting damage, healing)."""
        amounts, lasting, healing = [], [], 0
        for d in heightened(spell, rank):
            more = (by.attributes[casting.attribute if casting else by.build.key] if isinstance(by, Hero) else 4) if d.get("mod") else 0
            if d.get("category") == "persistent":
                lasting.append([d["dice"], d["type"]])
                continue
            n = self.sum(d["dice"], by.build.look if isinstance(by, Hero) else lambda p: 0) + more
            if d.get("heals"):
                healing += n
            amounts.append([n, d["type"]])
        if isinstance(by, Hero) and amounts:
            extra = sum(p["value"] for p in together([*by.flat({"spell-damage", "damage"}, node_facts(f"spell:{id_}", spell) | {f"item:rank:{rank}"}, {"spell.rank": rank, "item.rank": rank}), *by.boosts({"spell-damage"})]))
            amounts[0][0] += extra
        return amounts, lasting, healing

    def resolve_spell(self, by: Body, id_: str, spell: dict, rank: int, targets: list[Body], casting=None, cost=2) -> None:
        name = spell["name"]
        attack, dc = by.spell_numbers(casting)
        amounts, lasting, healing = self.roll_spell(by, id_, spell, rank, casting)
        kind = spell_kind(self.pack, id_)
        buff = spell.get("buff")
        if kind == "enemy" and targets and targets[0].side == by.side and not healing:
            targets = [t for t in targets if t.side != by.side]
        if healing or (kind == "ally" and healing):
            if id_ in ("heal", "harm") and cost == 2 and targets and "undead" not in targets[0].traits:
                healing += 8 * rank
            for t in targets:
                if "undead" in t.traits and "vitality" in spell["traits"]:
                    self.saved(by, id_, spell, rank, [t], [[healing, "vitality"]], [], dc)
                    continue
                got = self.heal(t, healing, by)
                self.say(f"{by.name} casts {name}: {t.name} regains {got} hit points" if got else f"{by.name} casts {name} on {t.name}", by, heal=got, target=t.id)
            if buff:
                self.bless(by, spell, buff, rank, targets, dc, quiet=True)
            return
        if id_ in ("force-barrage", "magic-missile"):
            shots = cost * (1 + (rank - 1) // 2)
            for i in range(shots):
                alive = [t for t in targets if t.hp > 0] or self.others(by)
                if not alive:
                    break
                t = alive[i % len(alive)]
                lost = self.hurt(t, [[self.tape.d(4) + 1, "force", False]], by)
                self.say(f"A shard of {name} hits {t.name} for {lost}{', who goes down' if t.hp == 0 and not t.is_hero else ''}", by, damage=lost, target=t.id, down=t.id if t.hp == 0 else None)
            return
        if "attack" in spell["traits"] and (amounts or lasting or spell.get("degrees")):
            for t in targets:
                facts = self.facts_about(by, t)
                parts = [{"name": "Spell attack", "value": attack}]
                if fall := self.penalty(by, None, self.struck, facts):
                    parts.append({"name": "Later attack", "value": fall})
                r = self.check(by, name if by.is_hero else f"{by.name}: {name}", parts, t.ac(facts) - (2 if "target:condition:off-guard" in facts and not t.cond("off-guard") else 0), selectors={"attack", "attack-roll", "spell-attack", "spell-attack-roll"}, facts=facts)
                if not r["ok"]:
                    self.say(f"{by.name}'s {name} misses {t.name}", by, r, target=t.id)
                    continue
                lost = self.hurt(t, [[n * (2 if r["crit"] else 1), k, False] for n, k in amounts], by, crit=r["crit"])
                for f, k in lasting:
                    if t.hp > 0:
                        self.lasting(t, f, k, by)
                words = self.follow(by, t, {"degrees": spell.get("degrees", {}), "lasts": time_of(spell)}, "cs" if r["crit"] else "s") if t.hp > 0 and spell.get("degrees") else ""
                self.say(f"{by.name}'s {name} hits {t.name}" + (f" for {lost}" if lost else "") + (f": {words}" if words else "") + (", who goes down" if t.hp == 0 and not t.is_hero else ""), by, r, damage=lost or None, target=t.id, down=t.id if t.hp == 0 else None)
            self.struck += 1
            self.after_attack(by)
            return
        if spell.get("save") and (amounts or lasting or spell.get("degrees") or spell.get("conditions")) and kind == "enemy":
            self.say(f"{by.name} casts {name}", by)
            return self.saved(by, id_, spell, rank, targets, amounts, lasting, dc)
        if buff:
            return self.bless(by, spell, buff, rank, targets, dc)
        if amounts and kind == "enemy":
            for t in targets:
                lost = self.hurt(t, [[n, k, False] for n, k in amounts], by)
                self.say(f"{by.name}'s {name} strikes {t.name} for {lost}{', who goes down' if t.hp == 0 and not t.is_hero else ''}", by, damage=lost, target=t.id, down=t.id if t.hp == 0 else None)
            return
        at = [t.name for t in targets if t is not by]
        self.say(f"{by.name} casts {name}" + (f" on {', '.join(at)}" if at else "") + f" ({brief(spell['text'])})", by, story=True)

    def saved(self, by: Body, id_: str, spell: dict, rank: int, targets: list[Body], amounts: list, lasting: list, dc: int) -> None:
        """Everyone aimed at rolls a save against the spell."""
        stat = spell["save"][0]
        lasts = time_of(spell)
        act = {"name": spell["name"], "traits": spell["traits"], "check": {"stat": stat, "basic": spell["save"][1]}, "degrees": spell.get("degrees") or None, "conditions": spell.get("conditions"), "lasts": lasts if lasts else 10, "sleep": "sleep" in spell["traits"]}
        if not act["degrees"]:
            act.pop("degrees")
        facts = {"magical", "damaging-effect" if amounts else "magical", *spell["traits"], *(f"item:trait:{t}" for t in spell["traits"])}
        self.power(by, act, targets, dc=dc, said=False, damage=[[str(n), k] for n, k in amounts] + [[f, k, "persistent"] for f, k in lasting], facts=facts)

    def bless(self, by: Body, spell: dict, buff: dict, rank: int, targets: list[Body], dc: int, quiet=False) -> None:
        """A spell that changes numbers for a while."""
        rounds = buff.get("rounds", time_of(spell))
        value = lambda v: int(by.build.value(by_rank(v, rank), None, {"spell.rank": rank}) or 0) if isinstance(by, Hero) else int(by_rank(v, rank)) if isinstance(by_rank(v, rank), int) else rank  # noqa: E731
        hit = []
        for t in targets:
            if buff.get("save"):
                r = self.save(t, buff["save"], dc, by, set(spell["traits"]))
                if r["ok"]:
                    self.say(f"{t.name} resists {spell['name']}", t, r if r.get("die") else None, target=t.id)
                    continue
            hit.append(t)
            if buff.get("temp"):
                self.gain_temp(t, value(buff["temp"]))
            for c, n in buff.get("cond", {}).items():
                self.afflict(t, c, n, by, rounds)
            if any(k in buff for k in ("mods", "resist", "next", "hardness", "id")):
                e = {"id": buff.get("id", spell["name"].casefold().replace(" ", "-")), "name": spell["name"], "mods": [{**m, "value": value(m["value"])} for m in buff.get("mods", [])]}
                if buff.get("resist"):
                    e["resist"] = [[k, value(n)] for k, n in buff["resist"]]
                if buff.get("next"):
                    e |= {"next": True, "twice": buff.get("twice", False), "value": value(buff.get("value", 0)), "type": buff.get("type", "status"), "next_on": buff.get("next_on")}
                if buff.get("hardness"):
                    e["hardness"] = value(buff["hardness"])
                self.add(t, e, by, rounds, ends=buff.get("ends", "start" if "start of your next turn" in spell["duration"] else "end"))
        if not quiet and hit:
            at = [t.name for t in hit]
            self.say(f"{by.name} casts {spell['name']}" + (f" on {', '.join(at)}" if at != [by.name] else ""), by, target=hit[0].id if hit[0] is not by else None)

    # --- things ---

    def use_item(self, key: str, use: dict) -> None:
        hero = self.hero
        item = hero.items.get(key)
        _, node, _ = known(self.pack, item) if item else ("", None, {})
        if not item or not node:
            raise Cant("they don't have that")
        act = node.get("act") or {}
        healing = next((f for f, k, *_ in act.get("damage", []) if k == "healing"), "") or healing_of(item.name)
        self.pay(max(1, cost_of(act.get("cost")) or 1) if cost_of(act.get("cost")) < 9 else 1)
        self.spend_item(key)
        if healing:
            friend = self.aim(use, "party")[0]
            got = self.heal(friend, self.sum(healing), hero)
            self.say(f"{hero.name} uses {item.name.lower()}: {friend.name} regains {got} hit points", hero, heal=got, target=friend.id)
        elif (act.get("check") or {}).get("stat") in ("fortitude", "reflex", "will") and (act.get("damage") or act.get("conditions")):
            self.power(hero, {**act, "name": item.name.lower(), "traits": node.get("traits", [])}, self.aim(use, most=99 if act.get("area") else 1), dc=act["check"].get("dc") if isinstance(act["check"].get("dc"), int) else by_level(LEVEL_DC, node.get("level", 1)))
        else:
            self.say(f"{hero.name} uses {item.name.lower()} ({brief(node['text'])})", hero, story=True)


POTIONS = {"minor": "1d8", "lesser": "2d8+5", "moderate": "3d8+10", "greater": "6d8+20", "major": "8d8+30"}


def healing_of(name: str) -> str:
    low = name.casefold()
    if not (re.search(r"heal(?!er)", low) or "elixir of life" in low) or not any(w in low for w in ("potion", "elixir", "draught", "salve")):
        return ""
    return next((v for k, v in POTIONS.items() if k in low), POTIONS["minor"])


def spell_kind(pack, id_: str) -> str:
    """Whom a spell is for: enemy, ally, party or self. Empty: nobody in particular, so the narrator tells what it does."""
    s = pack.spells[id_]
    if buff := s.get("buff"):
        return buff["who"]
    if any(d.get("heals") for d in (s.get("damage") or {}).values()) and "healing" in s["traits"]:
        return "ally"
    if "attack" in s["traits"] or s.get("save") or s.get("damage"):
        return "enemy"
    return ""


def brief(text: str) -> str:
    """The first sentences of a rules text, for the narrator."""
    text = re.sub(r"^(\(\d\) .*?\n|(Frequency|Requirements|Trigger|Effect)[^\n]*\n)*", "", text).replace("\n", " ")
    out = ""
    for part in re.split(r"(?<=[.!?])\s+", text):
        if out and len(out) + len(part) > 260:
            break
        out = f"{out} {part}".strip()
    return out[:400].rstrip(".")
