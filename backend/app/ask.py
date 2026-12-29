"""Questions about the rules, in the player's own words. The app reckons and the model only explains; nothing of it gets into the story."""
import asyncio
import random
import re
from functools import lru_cache

from .d6.dice import chance, code
from .d6.draft import prices
from .five.dice import Tape
from .llm import ChatRequest, LLMError
from .prompts import estimate_tokens
from .rules import COST_MARGIN, TARGETS
from .store import Invalid
from .systems import DRAFTS, built, engine
from .thinkfilter import ThinkFilter
from .world import plain, world_of

TASK = """You explain the rules of a game to its player, in a window beside the story. You are not the narrator: tell no story and invent nothing.
Answer only from the rules and numbers below. The app has done all the sums, and everything that still counts is in them already: use its numbers as they are, never add or take off anything, and never work out a number that isn't there. Name the numbers that matter and show the app's sum. If the answer isn't there, say that you don't know it.
What happened is over. For what the player can do now, only the parts after it count.
Say whose numbers they are: those of the player's character or of somebody else. If the player is wrong about something, say so kindly. Answer the question in the first sentence, then explain, and stay with what was asked. At most 120 words, plain words, no headings. Answer in the language of the question."""
THINKING, ANSWER = 3000, 500  # tokens
KEPT = 3  # earlier questions of the window that go along
ROLLS = 6  # replies with dice that are looked at

NAMES = {"simple_d20": "simple d20 rules", "dnd5e": "D&D 5e", "pf2e": "Pathfinder 2e", "opend6": "OpenD6", "cwn": "Cities Without Number"}
DIE = "- With an advantage two d20 are rolled and the better one counts, with a disadvantage the worse one."
RULES = {
    "simple_d20": f"""- A check is a d20 plus the skill plus half the level, against a target: easy {TARGETS['easy']}, medium {TARGETS['medium']}, hard {TARGETS['hard']}, very hard {TARGETS['very hard']}. In an attack the target is the enemy's defence.
- Reaching the target is a success. Missing it by {COST_MARGIN} or less is a success at a cost: it works, but something goes wrong, and an attack does half its damage. A 20 on the die is always a critical success and a 1 always a critical failure.
- Being poisoned, frightened, restrained, blinded or prone gives a disadvantage.
{DIE}
- One reply of the story is one roll. After a hit the damage of the weapon is rolled, and half the level is added.
- A short rest gives back half of the hit points, a long rest all of them.""",
    "dnd5e": f"""- An attack or check is a d20 plus the ability modifier, plus the proficiency bonus if trained. An attack hits when it reaches the target's armor class; a 20 on the die always hits and rolls the damage dice twice, a 1 always misses.
{DIE}
- In a round everyone has one action, one bonus action, one reaction and a move. The Attack action can hold more than one attack from some class levels on.
- Damage is rolled only after a hit: the dice of the weapon plus the ability modifier. Resistance halves it, vulnerability doubles it, immunity cancels it. Temporary hit points are lost first.
- A saving throw is a d20 plus the bonus of the save against the difficulty of the spell or effect. Often a success halves the damage.
- Spells above cantrips use a spell slot of their level or higher. In one turn only one spell can use a slot; cantrips, and reactions such as Shield in somebody else's turn, come on top. Only one spell that needs concentration can last at a time, and damage can end it.
- At 0 hit points a character falls and rolls a d20 each turn: 10 or more is a success. Three successes mean stable, three failures death.
- A short rest lets hit dice be spent to heal. A long rest gives back all hit points and spell slots.""",
    "pf2e": """- A check is a d20 plus the bonus, against a difficulty. An attack goes against armor class. Reaching it is a success, 10 or more above it a critical success, 10 or more below it a critical failure. A 20 on the die moves the result one step up, a 1 one step down.
- A critical hit doubles the damage. Damage is rolled only after a hit. Resistance takes a fixed number off, weakness adds one.
- A turn has three actions, and one reaction outside it. An attack takes one action, most spells two.
- The second attack in a turn is 5 worse and every later one 10 worse; with an agile weapon 4 and 8. This starts anew each turn. Trip, Grapple, Shove, Disarm and Reposition count as attacks here too.
- Bonuses of the same kind (circumstance, status, item) don't add up: only the best counts.
- Frightened, sickened and similar conditions take their number off checks. Frightened falls by 1 each turn. Off guard means 2 less armor class.
- A raised shield gives armor class until the next turn and can take part of a blow.
- At 0 hit points a character is dying and rolls against 10 plus the dying value each turn. Death comes at dying 4. Hero points roll a critical failure again or prevent death.""",
    "opend6": """- 3D means three six-sided dice added up. Three steps ("pips") make one die: 3D, 3D+1, 3D+2, 4D.
- To attack, roll the skill of the weapon. Without training in the skill its attribute is rolled{unskilled}. A hit needs 10, or more if the target dodges, parries or takes cover.
- One die of every roll is wild: a 6 is rolled again and added; a 1 is a slip, and it and the best other die don't count.
- Up to 4 actions fit in one round. They are chosen before the round begins. Every action after the first takes one die from all actions of that round, the first one included. No roll goes below 1D. Using a Force power is an action, and so is parrying, dodging or aiming.
- Only after a hit the damage is rolled: the weapon's dice, and with muscle weapons and fists the strength damage too. Where the app names no strength damage, a weapon gets none. The target rolls Strength plus armor against it. {wounds}
- Aiming is an action and gives one die more for the next shot, up to three when you keep aiming. Aiming and shooting in the same round cancel out, because the second action costs a die.
- A wound takes 1D from everything, a severe wound 2D, being nearly out 3D. Being stunned takes 1D.
- Character Points: 1 or 2 can be added to one action, never more, and each is one die more on its roll. {points} Outside a fight they also raise a skill or attribute for good, a pip at a time, and each only once between two finished quests. A finished quest brings 6 points, a won fight 1 to 3. Spent points are gone.
- A Fate Point doubles all of the character's own dice for one round, before anything is taken off.
- Force powers need their number and give nothing more for a higher roll, except a hard push. Targets of skill rolls: easy 8, medium 13, hard 18, very hard 23.""",
    "cwn": """- An attack is a d20 plus the bonus to hit, against armor class: one for shots and one for melee. A 20 always hits and a 1 always misses.
- A skill check is 2d6 plus the skill and the attribute modifier: easy 6, medium 8, hard 10, very hard 12. Untrained is 1 less.
- In a round everyone has one main action, such as one attack, and one move. Some things are done on the side.
- Damage is rolled only after a hit. Shock is damage a melee weapon does even on a miss, if the target's melee armor class is low enough.
- A deadly weapon also rolls its Trauma Die. If that reaches the target's trauma number, the damage is multiplied. Armor takes some damage in each fight before hit points are lost.
- A save is a d20 that has to reach the number on the sheet, so a low number is better.
- Shooting at somebody behind cover is 2 harder, 4 if they only defend.
- System Strain is what the body can take from healing, drugs and implants; 1 goes away each night. Without room for more, first aid doesn't work.
- At 0 hit points a character is mortally injured and has 6 rounds to be stabilized. A terrible wound can leave a lasting injury.""",
}
HOUSE = {"relaxed": "- This story is set to relaxed: the player's side takes less damage, and defeat costs nothing.", "deadly": "- This story is set to deadly: defeat is death."}


def rules_for(world, difficulty: str) -> str:
    text = RULES[world.rules_mode]
    if world.rules_mode == "opend6":
        less, off = str(world.house("rules.d6_unskilled", "3")), world.current_sheet.auto_off
        text = text.format(
            unskilled=f" and {less} is taken off the total" if less != "0" else ", without a penalty",
            wounds="What is above that comes off the body points." if world.house("rules.d6_damage", "wounds") == "body" else "Only damage above that hurts: 1 to 3 above stuns, 4 to 8 wounds, 9 to 12 takes out of the fight, 13 to 15 is a mortal wound, 16 or more kills. A second wound makes it a severe wound. Otherwise the hit does nothing. Enemies without a name go down at the first wound. One blow never kills the player's character or a companion outright: a mortal wound is the worst it can do.",
            points=" ".join(("The app is set not to spend one by itself on a near miss." if "character-points" in off else "The app spends one by itself when a roll misses by 4 or less.",
                             "It is set not to spend any against being taken down." if "last-stand" in off else "It spends up to two when a blow would take the character down.")))
    text += "\n- Where an ability of the character says something else, the ability counts."
    return "\n".join(x for x in (text, HOUSE.get(difficulty, "")) if x)


# --- what happened ---


def _signed(n: int) -> str:
    return f"+ {n}" if n >= 0 else f"- {-n}"


def rolled(r: dict) -> str:
    """The dice of one roll, with every bonus and the target."""
    if not r.get("dice"):
        return ""
    adds = "".join(f" {_signed(b['value'])} {b['name']}" for b in r.get("bonuses", []) if b["value"])
    if "wild" in r:
        thrown = [*map(str, r.get("plain", [])), *([f"wild die {' and '.join(map(str, r['wild']))}"] if r["wild"] else [])]
        step = int(r["code"].partition("+")[2] or 0) if r.get("code") else 0
        dice = f"{r['skill']}: {r.get('made') or r.get('code')}; dice {', '.join(thrown)}" + (f", + {step} for the pips" if step else "")
        dice += ", the wild 1 takes itself and the best other die away" if r.get("slip") else ""
        dice += f", bought with Character Points: {' and '.join(map(str, r['bought']))}" if r.get("bought") else ""
    elif r.get("sum"):
        dice = f"{r['skill']}: dice {', '.join(map(str, r['dice']))}{', the best two count' if len(r['dice']) > 2 else ''}"
    elif len(r["dice"]) > 1:
        dice = f"{r['skill']}: d20 {' and '.join(map(str, r['dice']))} ({', '.join(r.get('helped') or []) or ('rolled again' if r['edge'] == 'none' else r['edge'])}), {r['die']} counts"
    else:
        dice = f"{r['skill']}: d20 {r['die']}"
    won = r["ok"] if "ok" in r else "success" in r.get("outcome", "")
    before = f" = {r['die']}" if adds and ("wild" in r or r.get("sum")) else ""
    return f"{dice}{before}{adds} = total {r['total']}, needed {r['target']}: {r.get('outcome') or ('success' if won else 'failure')}"


def told(roll: dict, name: str) -> list[str]:
    """One saved roll, line by line, with everything the app reckoned."""
    if roll.get("events") is not None:
        out = []
        for e in roll["events"]:
            dice = rolled(e.get("roll") or {})
            thrown = (e.get("roll") or {}).get("damage_dice") or e.get("damage_dice")
            hurt = e.get("sums", "") + (f" Damage dice: {', '.join(f'd{d[0]} {d[1]}' if isinstance(d, (list, tuple)) else str(d) for d in thrown)}." if thrown else "")
            out.append(". ".join(x for x in (e["text"].rstrip("."), dice, hurt.strip()) if x))
        return out
    if roll.get("kind") in ("party", "finish"):
        return [f"{p['text']}" + (f" (d20 {p['die']} + {p['total'] - p['die']} = {p['total']}, needed {p['target']})" if p.get("die") is not None else "") for p in roll.get("party") or []]
    out = [rolled(roll)]
    against, foe = roll.get("against") or {}, roll.get("enemy_attack")
    who = against.get("name") or "The enemy"
    if first := roll.get("initiative"):
        out.append(f"Initiative: {name} {first['player']}, the enemy {first['enemy']}")
    if roll.get("dealt"):
        out.append(f"{who} takes {roll['dealt']} damage" + (f", {against['hp']} of {against['max_hp']} hit points left" if "hp" in against else ""))
    if foe:
        out.append(f"{who} attacks {name}: total {foe['total']}, needed {foe['armor_class']}: {'hit' if foe['hit'] else 'miss'}")
    if roll.get("damage_taken"):
        out.append(f"{name} takes {roll['damage_taken']} damage, {roll['hp']} of {roll['max_hp']} hit points left")
    return [x for x in [*out, *(p["text"] for p in roll.get("party") or [])] if x]


def happened(story: dict, most: int = ROLLS) -> list[dict]:
    """The newest replies with dice, newest first."""
    out, name, turns = [], story["player"]["name"], story["turns"]
    count = 0
    for i in range(len(turns) - 1, -1, -1):
        t = turns[i]
        if t["kind"] != "narrator":
            continue
        roll = (t["versions"][t["active_version"]]["meta"] or {}).get("roll")
        if roll and (lines := told(roll, name)):
            when = "The newest reply" if not count else "1 reply earlier" if count == 1 else f"{count} replies earlier"
            said = " ".join(turns[i - 1]["text"].split()) if i and turns[i - 1]["kind"] in ("do", "say", "story") else ""
            wild = any("wild" in (e.get("roll") or {}) and "made" not in e["roll"] for e in roll.get("events") or [])
            out.append({"title": when, "lines": [*([f"{name}'s player wrote: “{said[:200]}{'…' if len(said) > 200 else ''}”"] if said else []), *lines, *(["Where the dice of these rolls came from wasn't kept."] if wild else [])]})
            if len(out) == most:
                break
        count += 1
    return out


# --- what can be done now ---


def _effects(shown: dict, hero=None) -> list[str]:
    out = []
    for e in shown["effects"]:
        full = next((x for x in hero.effects if x["id"] == e["id"]), {}) if hero is not None else {}
        gives = [f"+{code(n)} {a.capitalize()}" for a, n in (full.get("attribute") or {}).items()] + [f"{n:+d} to {s}" for s, n in (full.get("bonus") or {}).items()] + ([f"+{code(full['armor'])} armor"] if isinstance(full.get("armor"), int) and hero is not None else [])
        left = e.get("left", "")
        last = re.match(r"1 rounds?$", left)
        out.append(e["name"] + (f" ({', '.join(gives)})" if gives else "") + (": still counts in the next round, and is over after it" if last else f": {left}{' left' if left[:1].isdigit() and 'to live' not in left else ''}, so it counts in the next round" if "round" in left else f": {left}" if left else ""))
    return out


def _d6_next(table, shown: dict) -> list[str]:
    hero = table.hero
    out = ["The dice for each action, by how many actions are chosen for the whole round:"]
    dodges = "defend" not in hero.sheet.auto_off
    if dodges:
        out.append("“Always dodge as well” is on, so in a fight the dodge is one of these actions.")

    def dice(skill: str, extra: int = 0, target: int = 0, flat: int = 0) -> str:
        each = []
        for n in range(1, 5):
            whole = max(3, hero.total(skill) + extra - 3 * (hero.hindered + n - 1))
            each.append(f"{n} action{'s' if n > 1 else ''} {code(whole)}" + (f" ({100 * chance(whole, target - flat):.0f}% to reach {target})" if target else ""))
        return ", ".join(each)

    def made(skill: str, extra: int = 0) -> str:
        return table.made_of(hero, skill, extra)

    for w in list(hero.weapons().values())[:6]:
        extra = hero.summed("aim") if w.ranged else 0
        flat = [(b["name"], b["value"]) for b in hero.bonuses(w.skill)] + ([("untrained", -table.unskilled)] if w.skill not in hero.trained and table.unskilled else [])
        total = sum(v for _, v in flat)
        after = f"; then {', '.join(f'{n} {v:+d}' for n, v in flat)}, together {total:+d} on the total" if flat else ""
        hurt = f"{code(w.damage)} + strength damage {code(hero.strength_damage)} = {hero.shown(w)}" if w.strength else f"{hero.shown(w)}, without strength damage"
        out.append(f"Attack with {w.name} ({table.name_of(w.skill)}: {made(w.skill, extra)}): {dice(w.skill, extra, 10, total)}{after}. Needed 10, or more if the target defends. Damage after a hit: {hurt}")
    for name, skill in (("Dodge", "dodge"), ("Parry", "melee combat")):
        out.append(f"{name} ({made(skill)}): {dice(skill)}")
    powers: dict[str, list[str]] = {}
    alone = lambda p: 100 * chance(max(3, hero.total(p["skill"]) - 3 * hero.hindered), p["difficulty"])  # noqa: E731
    for id_, p in table.pack.powers.items():
        if hero.total(p["skill"]) >= 3 and any(a["id"] == f"power:{id_}" and a["ready"] for a in shown["actions"]):
            powers.setdefault(p["skill"], []).append(f"{p['name']} {p['difficulty']} ({alone(p):.0f}%)")
    if hero.sheet.fate_points and not hero.fate:
        doubled = {table.name_of(s): code(max(3, 2 * hero.total(s) - 3 * hero.hindered)) for s in dict.fromkeys([*(w.skill for w in list(hero.weapons().values())[:6]), "dodge", *powers])}
        out.append("With a Fate Point, as the only action: " + ", ".join(f"{n} {c}" for n, c in doubled.items()) + "; each further action takes 1D off")
    for skill, some in powers.items():
        out.append(f"Force powers with {table.name_of(skill)} ({made(skill)}): {dice(skill)}. Needed for each, with the chance as the only action: {', '.join(some)}")
    return out


def _d20_next(world, table, shown: dict) -> list[str]:
    mode, hero = world.rules_mode, table.hero
    out = [{"dnd5e": "One action, one bonus action, one reaction and a move.", "pf2e": "Three actions and one reaction.", "cwn": "One main action and one move."}[mode]]
    weapons = hero.weapons() if mode == "pf2e" else {}
    for a in shown["actions"]:
        if a["kind"] not in ("attack", "offhand") or not a["ready"]:
            continue
        hurt = f"; damage after a hit: {a['damage']}" if a.get("damage") else ""
        if mode == "pf2e" and (w := weapons.get(a["id"].partition(":")[2])):
            steps = [a["hit"] + table.penalty(hero, w, n, set()) for n in range(3)]
            out.append(f"{a['name']}: first attack d20 {steps[0]:+d}, second {steps[1]:+d}, third and later {steps[2]:+d}, against armor class{hurt}")
        elif "hit" in a:
            many = f"{a['times']} attacks with one action, each " if a.get("times", 1) > 1 else ""
            out.append(f"{a['name']}{' (bonus action)' if a['cost'] == 'bonus' else ''}: {many}d20 {a['hit']:+d} against armor class{hurt}")
        else:
            out.append(f"{a['name']}: {a.get('text', '')}")
    if shown.get("spell_dc"):
        hit = shown.get("spell_attack")
        out.append("Spells: " + (f"d20 {hit:+d} to hit, " if hit is not None else "") + f"saves against {shown['spell_dc']}")
    return out[:14]


def _number(s: dict) -> str:
    return s.get("code") or (f"needs {s['needs']}" if "needs" in s else f"{s['bonus']:+d}")


def standing(world, name: str) -> tuple[list[dict], dict | None]:
    """The character and what the next round could be, as the app reckons it. Also what the actions window shows."""
    sheet = world.current_sheet
    carried = ", ".join(f"{i.name}{f' x{i.count}' if i.count > 1 else ''}{' (in use)' if i.equipped else ''}" for i in list(world.inventory.values())[:40])
    if not built(world):
        lines = [sheet.summary(), *([f"Carries: {carried}"] if carried else [])]
        if world.rules_mode == "simple_d20":
            lines.append(f"A short rest gives back up to {max(1, sheet.max_hp // 2)} hit points, a long rest all")
            lines.append(f"Level {sheet.level}. Bonus of each check, with half the level in it: " + ", ".join(f"{s} {n + sheet.level // 2:+d}" for s, n in sheet.skills.items()))
        return [{"title": f"{name}, the player's character", "lines": lines}], None
    system = engine(world)
    table = system.seat(world, name, Tape(random.Random(0)))
    shown, d6 = system.menu(table), world.rules_mode == "opend6"
    who = [f"{sheet.class_name or 'No class'}, level {sheet.level}" if not d6 else sheet.class_name, system.health_of(table.hero) if d6 else f"{sheet.hp} of {sheet.max_hp} hit points" + (f", {shown['temp_hp']} temporary" if shown.get("temp_hp") else "")]
    if not d6 and (ac := getattr(sheet, "armor_class", None)):
        melee = getattr(sheet, "melee_ac", None)
        who.append(f"armor class {ac}" + (f" against shots and {melee} in melee" if melee else ""))
    lines = [", ".join(x for x in who if x)]
    lines.append(("Attributes: " if d6 else "Saves: ") + ", ".join(f"{s['name']} {_number(s)}" for s in shown["saves"]))
    lines.append("Every number here has all its bonuses in it.")
    trained = [s for s in shown["skills"] if s["trained"]]
    lines.append("Trained: " + (", ".join(f"{s['name']} {_number(s)}" for s in trained) or "nothing"))
    if not d6:
        lines.append("Not trained: " + ", ".join(f"{s['name']} {_number(s)}" for s in shown["skills"] if not s["trained"]))
    if shown.get("resist"):
        hero = table.hero
        worn = [f"{(getattr(hero, 'armored', None) or ['armor'])[0]} {code(hero.worn)}"] if d6 and hero.worn else []
        lines.append(("Holds " if d6 else "Resists ") + ", ".join(shown["resist"]) + (f" ({' + '.join([*([] if hero.body_points else [f'Strength {code(hero.total('strength'))}']), *worn])}{'' if worn else '; wears no armor'})" if d6 else ""))
    for p in shown["pools"]:
        lines.append(f"{p['name']}: {p['left']}{f' of {p['max']}' if not p.get('points') and p['max'] else ''} left{', so nothing of it is used up' if p['left'] == p['max'] and not p.get('points') else ''}" + ("; at most 2 on one action" if d6 and p["id"] == "character" else "") + (f"; comes back: {p['back']}" if p.get("back") else ""))
    if shown["slots"]:
        lines.append("Spells ready to cast: " + ", ".join(a["name"] for a in shown["actions"] if a["kind"] == "spell"))
        lines.append("Spell slots left: " + ", ".join(f"level {s['level']}: {s['left']} of {s['max']}" for s in shown["slots"]))
    if carried:
        lines.append(f"Carries: {carried}")
    if d6 and (open_ := [p for p in prices(sheet) if not p["done"] and (p["cost"] <= sheet.character_points or p["id"] in table.hero.trained)]):
        lines.append("Character Points for one pip more, without what is only going on for now: " + ", ".join(f"{p['name']} {p['now']} to {p['next']} costs {p['cost']}" for p in sorted(open_, key=lambda p: (p["id"] not in table.hero.trained, p["cost"]))[:20]))
    if able := _abilities(shown):
        lines.append(f"Abilities: {' '.join(able)}")
    on = [a["name"] for a in shown["automatic"] if not a.get("off")]
    off = [a["name"] for a in shown["automatic"] if a.get("off")]
    if on:
        lines.append(f"The app does by itself: {'; '.join(on)}")
    if off:
        lines.append(f"Turned off, so the app doesn't do it: {'; '.join(off)}")
    extra = {}
    if world.rules_mode == "dnd5e":
        best = max(sheet.modifier("strength"), sheet.modifier("dexterity") if table.hero.is_monk else -9)
        extra = dict.fromkeys(("Grapple", "Shove"), f" The creature has to reach {8 + sheet.proficiency + best} with its save.")
    ways = [f"{a['name']}: {a['text']}{extra.get(a['name'], '')}" + (f" (d20 {a['hit']:+d})" if isinstance(a.get("hit"), int) else "") for a in shown["actions"] if a["kind"] not in ("attack", "offhand", "spell", "power") and a.get("text")]
    out = [{"title": "The next round" if shown["fighting"] else "If it came to a fight", "lines": _d6_next(table, shown) if d6 else _d20_next(world, table, shown)}]
    hidden = [e for e in getattr(sheet, "effects", []) if e.get("hidden") and not d6]  # such as the spell Shield: on for a moment
    effects = _effects(shown, table.hero if d6 else None)
    for e in hidden:
        armor = sum(m["value"] for m in e.get("mods") or [] if m.get("k") == "ac" and isinstance(m.get("value"), int))
        effects.append(e["name"] + (f" ({armor:+d} armor class)" if armor else "") + (": only until the character's next turn begins" if e.get("rounds") == 1 else ""))
    if ways:
        out.append({"title": "What else can be done in a round", "lines": [w if len(w) <= 260 else w[:260] + "…" for w in ways[:30]]})
    if effects:
        out.append({"title": f"Going on for {name}, already counted above", "lines": effects})
    else:
        out.append({"title": f"Going on for {name}", "lines": ["Nothing. Whatever helped or hindered in earlier rounds is over."]})
    out.append({"title": f"{name}, the player's character", "lines": lines})
    if shown["foes"]:
        out.append({"title": "Enemies", "lines": [f"{f['name']}: {_hurt(f, d6)}{', ' + ', '.join(f['conditions']) if f['conditions'] else ''}{', ' + f['facts'] if f.get('facts') else ''}" for f in shown["foes"]]})
    return out, shown


def _abilities(shown: dict) -> list[str]:
    """What the character is good at besides numbers, each in its first sentences."""
    out = {}
    for f in shown["features"]:
        text = " ".join(re.sub(r"\*+", "", f.get("text") or "").split())
        short = text if len(text) <= 260 else text[:260].rpartition(". ")[0] + "." if ". " in text[:260] else text[:260] + "…"
        out[f["name"]] = f"{f['name']}: {short}" if short else f"{f['name']}."
    return list(out.values())[:30]


def _hurt(f: dict, d6: bool) -> str:
    if d6 and f["max_hp"] == 3:
        return {3: "unhurt", 2: "wounded", 1: "badly wounded"}.get(f["hp"], "down")
    return f"{f['hp']} of {f['max_hp']} {'body' if d6 else 'hit'} points"


# --- what the rules say about something named ---


@lru_cache(maxsize=4)
def book(mode: str) -> dict[str, tuple[str, str]]:
    """Everything with a name of its own in the rules: weapons, spells, powers, skills."""
    out: dict[str, tuple[str, str]] = {}
    every = DRAFTS[mode].creator()
    for group in ("shop", "magic", "powers", "spells", "features", "options", "feats", "skill_list"):
        entries = every.get(group) or []
        for e in entries.values() if isinstance(entries, dict) else entries:
            more = [f"costs {e['cost']}" if group == "shop" else "", f"level {e['level']}" if group == "spells" and e.get("level") else "", f"needed {e['difficulty']}" if e.get("difficulty") else "", f"belongs to {e['attribute']}" if e.get("attribute") else ""]
            name = re.sub(r" \((?:Edge|Focus|general|\w+ \d+)\)$", "", e["name"])
            text = ". ".join(x for x in (", ".join(x for x in more if x), " ".join((e.get("text") or "").split())) if x)
            if text and len(name) > 2:
                out.setdefault(plain(name), (name, text))
    return out


def _stem(word: str) -> str:
    """ "grappling" is "grapple"."""
    return re.sub(r"(?:ing|ed|es|s|e)$", "", word) if len(word) > 4 else word


def named(world, shown: dict | None, question: str) -> list[str]:
    """What the player asks about by name: first as it is for this character, then as the rules have it."""
    if not shown:
        return []
    asked, found = f" {plain(question)} ", {}
    asked += re.sub(r"s(?= )", "", asked)  # "blaster rifles"
    words = {_stem(w) for w in plain(question).split()}
    here = lambda n: len(n) > 2 and (f" {n} " in asked or {_stem(w) for w in n.split() if w not in ("a", "an", "the", "of", "to")} <= words)  # noqa: E731
    for a in shown["actions"]:
        if here(key := plain(a["name"])) and a.get("text"):
            found[key] = f"{a['name']}: {a['text']}"
    for word, skill in (shown.get("alike") or {}).items():
        if here(word) and plain(skill) != word and (s := next((s for s in shown["skills"] if s["name"] == skill), None)):
            found[word] = f"{word.capitalize()} is rolled with {skill}: {_number(s)} for this character, every bonus included{'' if s['trained'] else ', untrained'}"
    for f in shown["features"]:
        if here(key := plain(re.sub(r" \(.*\)$|:.*$", "", f["name"]))) and f.get("text"):
            found.setdefault(key, f"{f['name']}: {f['text']}")
    for key, (name, text) in book(world.rules_mode).items():
        if here(key):
            found.setdefault(key, f"{name}: {text}")
    keys = sorted(found, key=len, reverse=True)
    keys = [k for k in keys if not any(k != o and f" {k} " in f" {o} " for o in keys)]  # "blaster" inside "blaster rifle"
    return [found[k][:900] for k in keys[:5]]


def facts(story: dict, question: str, room: int, difficulty: str = "normal") -> tuple[str, list[dict]]:
    """(everything the model may answer from, the numbers shown beside the answer)"""
    world = world_of(story)
    now, shown = standing(world, story["player"]["name"])
    about = named(world, shown, question)
    write = lambda s: f"{s['title'].upper()}\n" + "\n".join(f"- {x}" for x in s["lines"])  # noqa: E731
    parts = [f"RULES ({NAMES[world.rules_mode]})\n{rules_for(world, difficulty)}", *(["FROM THE RULES\n" + "\n".join(f"- {x}" for x in about)] if about else []), *map(write, now)]
    before = len(parts) - len(now)
    rounds, room = [], room - estimate_tokens("\n\n".join(parts))
    for r in happened(story):
        if (room := room - estimate_tokens(write(r))) < 0:
            break
        rounds.append(r)
    past = "WHAT HAPPENED, WITH ALL ROLLS\n" + ("\n\n".join(map(write, rounds)) if rounds else "No dice were rolled in the newest replies.")
    text = "\n\n".join([*parts[:before], past, "HOW IT IS NOW", *parts[before:]])
    aside = [*([{"title": "From the rules", "lines": about}] if about else []), *rounds[:2], *now]
    return text, aside


class Asker:
    """One question at a time for each story. The story always comes first."""

    def __init__(self, store, roles, generator):
        self.store, self.roles, self.generator = store, roles, generator
        self.running: dict[str, asyncio.Task] = {}

    async def stop(self, story_id: str) -> bool:
        if not (task := self.running.pop(story_id, None)):
            return False
        task.cancel()
        await asyncio.wait({task})
        return True

    async def stop_all(self) -> None:
        for story_id in list(self.running):
            await self.stop(story_id)

    async def ask(self, story_id: str, question: str, earlier: list[tuple[str, str]]) -> dict:
        if world_of(self.store.get_story(story_id)).rules_mode == "none":
            raise Invalid("This story is played without a game system, so there are no rules to ask about.")
        await self.stop(story_id)
        task = self.running[story_id] = asyncio.create_task(self._ask(story_id, question, earlier))
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()
            raise
        finally:
            if self.running.get(story_id) is task:
                del self.running[story_id]
        if task.cancelled():
            return {"answer": "", "stopped": True, "facts": []}
        return task.result()

    async def _ask(self, story_id: str, question: str, earlier: list[tuple[str, str]]) -> dict:
        while self.generator.is_running(story_id):
            await asyncio.sleep(0.2)
        self.generator.idle.clear()  # pictures wait, as they do for a reply
        try:
            await self.generator.cards.pause(story_id)  # the player waits for this one
            if self.generator.before_reply:
                await self.generator.before_reply()
            info, profile = await self.roles.pick("helper", story_id)
            think = "thinking" in info.capabilities
            size = min(THINKING if think else ANSWER, profile.num_ctx // 3)
            before = [m for q, a in earlier[-KEPT:] for m in ({"role": "user", "content": q}, {"role": "assistant", "content": a[:1500]})]
            room = profile.num_ctx - size - 100 - estimate_tokens(TASK + question) - sum(estimate_tokens(m["content"]) for m in before)
            text, aside = facts(self.store.get_story(story_id), question, room, self.roles.values(story_id)["rules.difficulty"])
            request = ChatRequest(info.name, [{"role": "system", "content": f"{TASK}\n\n{text}"}, *before, {"role": "user", "content": question}], size,
                                  {**profile.options(), "temperature": 0.3, "presence_penalty": 0}, think, profile.keep_alive, None, "question")
            thoughts, answer = ThinkFilter(), ""
            async for chunk in self.roles.client.chat(request):
                reset, piece = thoughts.feed(chunk.text)
                answer = piece if reset else answer + piece
            answer = (answer + thoughts.finish()).strip()
            if not answer:
                raise LLMError("The model thought about it for too long and didn't answer. Ask again, perhaps in other words.")
            return {"answer": answer, "stopped": False, "facts": aside, "model": info.name}
        finally:
            if not self.generator.running:
                self.generator.idle.set()
            self.generator.resume_cards(story_id)
