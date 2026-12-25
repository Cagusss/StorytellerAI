"""What magic items do at the table, beside the words they share with spells and class abilities."""
from . import items as things
from .bodies import Creature, Hero
from .build import SHORT
from .dice import value
from .ops import Cant


def steps_left(build, a: dict) -> list[int]:
    """The levels, or numbers of charges, that can be paid for now."""
    pool = f"item:{a['item']}"
    return [n for n, cost in a["steps"] if build.left(pool) >= cost]


class Things:
    def use_item_spell(self, use: dict, a: dict) -> None:
        """A spell that comes from the thing and not from the one who holds it."""
        hero: Hero = self.hero
        id_ = a["casts"]
        spell = self.pack.spells[id_]
        if hero.has("no_spells") and not hero.has("beast_spells"):
            raise Cant("they can't cast spells right now")
        if spell.get("picks_spell") and use.get("spell") not in self.pack.spells:
            raise Cant("pick a spell first")
        level, spend = self.item_cost(use, a)
        if a.get("scroll") and (why := self.unread(id_)):
            raise Cant(f"{why}. The scroll keeps its magic and can still be read by someone else")
        ability = hero.build.casting or max(("int", "wis", "cha"), key=hero.mod)

        def pay():
            for p, n in spend.items():
                hero.sheet.used[p] = hero.sheet.used.get(p, 0) + n
            if a.get("consume"):
                self.spent_items.append(a["item"])

        if a.get("scroll") and spell["level"] > hero.build.max_slot:
            self.pay(a["cost"])
            pay()
            r = self.check(hero, "", 10 + spell["level"], ability, label=f"Reading the scroll ({SHORT[ability].capitalize()})")
            self.say(f"{hero.name} {'reads the scroll right' if r['ok'] else 'gets the scroll wrong, and it crumbles to dust'}", hero, r)
            if not r["ok"]:
                return
            pay = None
            a = {**a, "cost": "free"}
        self.cast(hero, id_, level, ability, use, pay, thing=a)

    def item_cost(self, use: dict, a: dict) -> tuple[int, dict]:
        """(level or number of charges, what is spent). Raises when there isn't enough."""
        build, spend, level = self.hero.build, a.get("spend", {}), a.get("level", 0)
        if a.get("steps"):
            fits = steps_left(build, a)
            if not fits:
                raise Cant("no charges left")
            level = int(use.get("slot") or fits[0])
            if level not in fits:
                raise Cant("not enough charges left for that")
            spend = {f"item:{a['item']}": dict(a["steps"])[level]}
        for p, n in spend.items():
            if build.left(p) < n:
                raise Cant("it has to wait before it works again" if "." in p else "no charges left")
        return level, spend

    def unread(self, spell_id: str) -> str:
        """Why they can't make sense of a scroll."""
        build = self.hero.build
        if build.sheet.class_id in self.pack.spells[spell_id]["classes"] or spell_id in build.spells or any(True for _ in self.hero.mods("scrolls")):
            return ""
        return "the spell isn't on their class's list"

    def wear_out(self) -> None:
        """After the round: some things break or lose their magic with the last charge, others note when they were used."""
        hero = self.hero
        for id_, p in hero.build.pools.items():
            if "item" not in p or hero.sheet.used.get(id_, 0) <= self.used_before.get(id_, 0):
                continue
            if hours := p.get("hours"):
                hero.sheet.used[f"{id_}@"] = self.now + 60 * (hours if isinstance(hours, int) else self.throw(hours, {}))
            if hero.build.left(id_) or not (last := p.get("last")):
                continue
            name = hero.items[p["item"]].name
            if last in ("breaks", "fades") and self.tape.d(20) != 1:
                continue
            if last in ("breaks", "gone"):
                self.spent_items.append(p["item"])
                self.say(f"The last of the magic is used, and {name} is destroyed", hero)
            else:
                self.faded.append(p["item"])
                self.say(f"The last of the magic is used, and {name} is an ordinary thing now", hero)

    # --- words of the rules pack that mostly items use ---

    def op_if(self, o, by, targets, ctx):
        """{"die": the roll was at least this, "kinds", "not_kinds", "hp_max", "then", "else"}"""
        done = False
        for t in targets:
            ok = ctx.get("die", 0) >= o.get("die", 0) and ("kinds" not in o or t.kind in o["kinds"]) and t.kind not in o.get("not_kinds", ()) and t.hp <= o.get("hp_max", 9999)
            if (ops := o["then"] if ok else o.get("else")) and t.hp > 0:
                done = self.do(ops, by, [t], ctx) or done
        return done

    def op_roll(self, o, by, targets, ctx):
        """One of several results, by a die: {"die": 10, "table": [[2, [ops]], …]}"""
        d = self.tape.d(o["die"])
        return self.do(next((ops for top, ops in o["table"] if d <= top), []), by, targets, ctx)

    def op_cast_thing(self, o, by, targets, ctx):
        """A spell set off by something else, such as a wand of wonder."""
        id_, use = o["spell"], {k: v for k, v in (ctx.get("use") or {}).items() if k == "targets"} | {k: o[k] for k in ("form", "option") if k in o}
        spell = self.pack.spells[id_]
        self.cast(by, id_, o.get("level", spell["level"]), by.build.casting or "int", use,
                  thing={"cost": "free", "dc": ctx.get("dc", 15), "attack": 7, "self": o.get("self"), "free_concentration": o.get("free_concentration")})

    def op_pearl(self, o, by, targets, ctx):
        """The highest spent slot up to a level comes back."""
        level = next((i for i in range(o["max"], 0, -1) if by.sheet.slots_used[i - 1] > 0), 0)
        if not level:
            raise Cant("no spell slot is spent that it could bring back")
        by.sheet.slots_used[level - 1] -= 1
        self.say(f"{by.name} regains a spell slot of level {level}", by)

    def op_raise_score(self, o, by, targets, ctx):
        """A manual or tome read to the end."""
        a, raised = o["ability"], by.sheet.custom.setdefault("raised", {})
        raised[a] = raised.get(a, 0) + max(0, min(o["value"], 30 - by.build.scores[a]))
        self.say(f"{by.name}'s {SHORT[a].capitalize()} rises for good", by)

    def op_break_free(self, o, by, targets, ctx):
        """The thing itself may break: a chance of 1 in `chance`, with what that does."""
        if self.tape.d(o["chance"]) == 1:
            self.spent_items.append(ctx["act"]["item"])
            self.say(f"{ctx['act']['label']}: it bursts", by)
            self.do(o["then"], by, [by], ctx)

    def op_tell_item(self, o, by, targets, ctx):
        """The rules text goes to the narrator, who plays what the app has no numbers for."""
        item = by.items.get(ctx["act"]["item"])
        text = " ".join((o.get("text") or things.of(self.pack, item)[1]["text"]).split())
        self.say(f"What {item.name} does: {text if len(text) <= 420 else text[:420].rsplit(' ', 1)[0] + ' …'}", by, story=True)

    def op_ring_ram(self, o, by, targets, ctx):
        self.say(f"{targets[0].name} is pushed {5 * ctx.get('slot', 1)} feet away", targets[0])

    def op_steal_life(self, o, by, targets, ctx):
        """Killed outright on a failed save; the thing pays for it only then."""
        for t in targets:
            if by.build.left(f"item:{o['_item']}") and not self.save(t, o["save"], by, ctx, vs=())["ok"]:
                by.sheet.used[f"item:{o['_item']}"] = by.sheet.used.get(f"item:{o['_item']}", 0) + 1
                self.say(f"{t.name}'s life is torn out", by, target=t.id)
                self.op_kill({}, by, [t], ctx)

    def op_behead(self, o, by, targets, ctx):
        """Deadly for whoever has a head and isn't too mighty; the rest take heavy damage."""
        for t in targets:
            headless = t.kind in ("ooze", "plant", "elemental") or "slashing" in t.resist("immune") or isinstance(t, Creature) and (t.info.get("size") in ("Huge", "Gargantuan") or t.info.get("legendary_resistance"))
            if headless:
                n = self.deal(t, [[30, "slashing"]], by)
                self.say(f"The blade bites deep into {t.name} for {n} more", by, target=t.id, damage=n)
            else:
                self.say(f"{t.name} loses their head", by, target=t.id)
                self.op_kill({}, by, [t], ctx)


    def op_test(self, o, by, targets, ctx):
        """A save with something for each outcome: {"save", "fail": [ops], "ok": [ops]}"""
        for t in targets:
            r = self.save(t, o["save"], by, ctx)
            if r["ok"]:
                self.say(f"{t.name} withstands {ctx.get('label', 'it')}", t, r)
            self.do(o.get("ok" if r["ok"] else "fail", []), by, [t], ctx)

    def op_strike(self, o, by, targets, ctx):
        """An attack roll the thing makes, with a bonus of its own."""
        return self.op_spell_attack(o, by, targets, {**ctx, "spell_bonus": int(value(o["bonus"], self.env(by, ctx)))})

    def op_strain(self, o, by, targets, ctx):
        """From the second use in a day on it takes its toll."""
        if by.sheet.used.get(next(iter(ctx["act"]["spend"])), 0) > 1 and not self.save(by, o["save"], None, ctx)["ok"]:
            self.do(o["fail"], by, [by], ctx)

    def op_coat(self, o, by, targets, ctx):
        """Oil that makes an ordinary blade magical."""
        held = [w for w in by.weapons().values() if w.item in by.items and w.type in ("slashing", "piercing") and not w.ranged and not things.of(self.pack, by.items[w.item])[0]]
        if not held:
            raise Cant("they have no ordinary blade to coat")
        w = max(held, key=lambda w: (by.items[w.item].equipped, value(w.dice, by.env())))
        by.items[w.item].magic, by.items[w.item].ref = o["magic"], w.ref
        self.say(f"{by.items[w.item].name} takes on a magical edge, {self.pack.items[o['magic']]['name'].split()[-1]} to hit and damage", by)

    def op_stored_slot(self, o, by, targets, ctx):
        """Energy a rod has swallowed becomes a spell slot."""
        pool = f"item:{ctx['act']['item']}"
        stored = by.sheet.used.get(pool, 0) - by.sheet.used.get(f"{pool}.out", 0)
        level = next((i for i in range(min(5, by.build.max_slot, stored), 0, -1) if by.sheet.slots_used[i - 1] > 0), 0)
        if not level:
            raise Cant("no slot is spent that the stored energy could pay for")
        by.sheet.used[f"{pool}.out"] = by.sheet.used.get(f"{pool}.out", 0) + level
        by.sheet.slots_used[level - 1] -= 1
        self.say(f"The stored energy becomes a spell slot of level {level}", by)

    def op_retribution(self, o, by, targets, ctx):
        """A staff broken over the knee: all its magic at once."""
        left = by.build.left(f"item:{ctx['act']['item']}")
        self.op_damage({"op": "damage", "value": str(o["times"] * left), "type": "force", "save": {"ability": "dex", "dc": 17}, "half": True}, by, self.others(by), ctx)
        if self.tape.d(2) == 1:
            self.say(f"{by.name} is torn away to another plane before the blast", by)
        else:
            n = self.deal(by, [[16 * left, "force"]], None)
            self.say(f"The blast hits {by.name} for {n}", by, damage=n, target=by.id)
