"""Turns what the player wrote or clicked into a plan for the round, and the result into words for the narrator."""
import random
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .arms import arm, hand_out
from .blows import how_bad, state
from .five.dice import Tape
from .rules import Danger, Difficulty, Edge, Surroundings, NpcStats, ask_for_everything
from .speech import QUOTE
from .systems import engine
from .world import Person, find_person, meet, new_id, plain

JUDGE = """You are the referee of a {game} game. Read the player's action and say which rules apply. You don't decide the result; the app rolls the dice.

{frequency}
- uses: the attacks, spells and abilities from the list below that the player clearly uses in this action, in order. Copy each name exactly as listed. Attacking someone always means one of the attacks. Never add one the player didn't mean. Empty when the action is something else.
- targets of a use: the names of those it is aimed at, as recorded or as the story calls them; "me" for the player.
- Words the player says to somebody are never a use, even if they speak of a power, a weapon or a spell, unless they name it in order to use it.
- needs_roll with skill and difficulty: only for something else that is risky, such as sneaking, climbing or persuading. Never for a use from the list, talk without stakes, looking around, or things anyone could do.
- edge: advantage or disadvantage only for a clear reason in the scene.
- surroundings: whether the recorded weather, light, terrain or hazards help or hinder this very skill check. Count them here, not in difficulty or edge.
- danger: the physical harm the player risks by failing the skill check, not from enemies.
- enemies: only those who attack the player now, or whom the player attacks or harms now, and who aren't in the fight yet. Count everyone who joins in, such as both bandits of a camp when one is shot. People who are merely hostile, suspicious or nearby don't belong here.
- fight_ends: only if this action ends the fight that is going on, by escaping, surrendering or making peace.

Skills: {skills}

The player's character has:
{actions}"""


class Used(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    name: str = Field(description="Exactly as listed")
    targets: list[str] = Field([], description="Names of who it is aimed at")
    slot_level: Annotated[int, Field(ge=0, le=9)] = Field(0, description="Only if the player names a higher spell level, otherwise 0")


class Enemy(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    name: str = Field(description="The recorded name, or what they are in one or two words, singular, such as goblin")
    count: Annotated[int, Field(ge=1, le=12)] = 1
    threat: Literal["ordinary", "trained", "dangerous", "monstrous"] = "ordinary"


class Ruling(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    uses: list[Used] = Field([], description="Attacks, spells and abilities from the list that the player uses")
    enemies: list[Enemy] = Field([], description="New enemies in the fight; usually empty")
    needs_roll: bool = Field(False, description="Is a skill check needed? False when something in uses covers it")
    skill: str = Field("", description="One name from the list of skills")
    difficulty: Difficulty = "medium"
    edge: Edge = "none"
    danger: Danger = "none"
    surroundings: Surroundings = "none"
    surroundings_reason: str = Field("", description="Which one, in two or three words")
    fight_ends: bool = False


def listing(shown: dict) -> str:
    """The names a model can pick from, short enough to send every turn."""
    groups: dict[str, list[str]] = {}
    for a in shown["actions"]:
        if a.get("auto"):
            continue
        kind = {"attack": "Attacks", "offhand": "Attacks", "spell": "Spells", "ability": "Abilities", "item": "Things to use", "power": "Force powers", "basic": "Anyone can"}[a["kind"]]
        groups.setdefault(kind, []).append(a["name"])
    extras = list(dict.fromkeys(r["name"] for a in shown["actions"] for r in a.get("riders") or []))
    lines = [f"{k}: {', '.join(dict.fromkeys(v))}" for k, v in groups.items()]
    if extras:
        lines.append(f"Added to an attack or spell, listed as a further use: {', '.join(extras)}")
    return "\n".join(lines)


def _words(text: str) -> str:
    return re.sub(r"^(the|a|an|my|his|her|their) ", "", plain(text))


OTHER = re.compile(r"(second|third|fourth|last|next|other|another|remaining) \w")
COMMON = {"strike", "striking", "attack", "spell", "blow", "master", "cunning", "tactical", "hand", "open", "with", "improved", "point", "points"}


def meant(rider: dict, said: str | None) -> bool:
    """Models add extras nobody asked for. One counts only if the player's own words come near its name."""
    if said is None:
        return True
    spoken = {w[:4] for w in re.findall(r"[a-z]{4,}", said.casefold())}
    return any(w[:4] in spoken for w in re.findall(r"[a-z]{4,}", rider["name"].casefold()) if w not in COMMON)


USES = re.compile(r"\b(?:use|using|cast|casting|invoke|activate|call(?:ing)? on|reach(?:ing)? (?:for|out with|into) the force)\b", re.I)


def named(power: str, spoken: str) -> bool:
    """Do these words name the power itself, or say that it is used?"""
    name, text = plain(power.partition(":")[2] or power), f" {plain(spoken)} "
    return f" {name} " in text or bool(USES.search(spoken)) and any(f" {w}" in text for w in name.split() if len(w) > 3)


def planned(world, story_name: str, shown: dict, ruling: Ruling, text: str, *, cards: bool, said: str | None = None, only_talk: bool = False) -> dict:
    """A plan the table can play, from the model's ruling. Names it made up are dropped."""
    foes = newcomers(world, story_name, ruling.enemies, text, cards=cards)
    down = [(k, p.name) for k, p in world.characters.items() if p.here and p.alive and fallen(world, p)]
    finish: list[str] = []
    by_name: dict[str, dict] = {}
    for a in shown["actions"]:
        if not a.get("auto"):
            by_name.setdefault(plain(a["name"]), a)
    extras = {plain(r["name"]): r for a in shown["actions"] for r in a.get("riders") or []}
    uses: list[dict] = []
    riders: list[str] = []
    skills, tried, talk = {plain(s["name"]): s["name"] for s in shown["skills"]}, "", said if only_talk else ""
    for u in ruling.uses:
        wanted = plain(u.name)
        action = by_name.get(wanted)
        if not action and wanted in skills:  # "Sense" is a skill, and not a part of the name "Danger Sense"
            tried = tried or skills[wanted]
            continue
        if not action and len(near := [a for n, a in by_name.items() if len(wanted) > 3 and (f" {wanted} " in f" {n} " or f" {n} " in f" {wanted} ")]) == 1:
            action = near[0]
        if talk and action and not named(action["name"], talk):
            continue  # words to somebody are only words
        if wanted in extras and wanted not in by_name:
            if not extras[wanted]["ready"] or not meant(extras[wanted], said):
                continue
            riders.append(extras[wanted]["id"] + (f"@{u.slot_level}" if u.slot_level else ""))
            continue
        if not action:
            continue
        uses.append({"id": action["id"], "names": u.targets, "target": action.get("target", ""), "slot": u.slot_level,
                     **({"offhand": True} if action.get("offhand") else {})})
    hostile = [u for u in uses if u["target"] in ("enemy", "enemies", "foes", "one")]
    for u in list(hostile):  # aimed at someone who already lies on the ground
        if not foes and u["names"] and (hit := [i for n in u["names"] for i in pick(down, n)]):
            finish += hit
            uses.remove(u)
            hostile.remove(u)
    if hostile and not foes and not world.fight:  # the model named a target but no enemy
        named = [Enemy(name=n) for u in hostile for n in u["names"] if _words(n) not in ("me", _words(story_name))]
        foes = newcomers(world, story_name, named, text, cards=cards)
    who = everyone(world, story_name, foes)
    if hostile and foes and not world.fight:  # the model listed one guard as an enemy, and the shot goes at the other
        kinds = {w for f in foes for w in re.sub(r" \d+$", "", _words(f["name"])).split()[-1:]}
        missing = [n for u in hostile for n in u["names"] if not pick(who, n) and _words(n) and re.sub(r"s$", "", _words(n).split()[-1]) not in kinds]
        if missing:
            foes = [*foes, *newcomers(world, story_name, [Enemy(name=n) for n in dict.fromkeys(missing)], text, cards=cards)]
            who = everyone(world, story_name, foes)
    if hostile and world.fight:  # "the second ganger" stood by until now, and shooting at them brings them in
        late = [n for u in hostile for n in u["names"] if not pick(who, n) and (OTHER.match(_words(n)) or find_person(world, n))]
        if joined := newcomers(world, story_name, [Enemy(name=n) for n in late], text, cards=cards):
            foes = [*foes, *joined]
            who = everyone(world, story_name, foes)
    for u in uses:
        wide = u["target"] in ("enemies", "foes") and not u["id"].startswith("attack:")
        u["targets"] = list(dict.fromkeys(i for n in u.pop("names") for i in pick(who, n, wide)))
        u.pop("target")
    loose = [r for r in riders if any(r == x["id"] for x in shown.get("check_riders", []))] if not uses else []  # goes with the skill check
    for r in riders:
        carrier = next((u for u in uses if any(r.partition("@")[0] == x["id"] for a in shown["actions"] if a["id"] == u["id"] for x in a.get("riders") or [])), None)
        if carrier:
            carrier.setdefault("riders", []).append(r)
    check = None
    if (ruling.needs_roll or tried and not only_talk) and not uses and not finish:
        check = {"id": "check", "skill": skill_name(shown, ruling.skill if ruling.needs_roll and ruling.skill else tried), "dc": engine(world).difficulty(ruling.difficulty, world.current_sheet.level), "edge": ruling.edge, "harm": engine(world).HARM.get(ruling.danger, "")}
        if ruling.surroundings != "none" and (place := world.place) and any((place.weather, place.temperature, place.light, place.terrain, place.hazards)):
            check["extra"] = [{"name": ruling.surroundings_reason.strip()[:40] or "surroundings", "value": engine(world).WORTH[ruling.surroundings]}]
        if loose:
            check["riders"] = loose
        uses.append(check)
    ends = "" if not (ruling.fight_ends and world.fight) else "success" if check else "always"
    return {"uses": uses, "foes": foes, "ends": ends, **({"finish": finish} if finish else {})}


def skill_name(shown: dict, wanted: str) -> str:
    names = [s["name"] for s in shown["skills"]]
    low = wanted.casefold()
    found = next((n for n in names if n.casefold() == low), None) or next((n for n in names if low and (n.casefold() in low or low in n.casefold())), None)
    if found or (found := shown.get("alike", {}).get(low)):
        return found
    ability = next((s["name"] for s in shown["saves"] if low.startswith(s["name"].casefold())), "")
    return f"{ability} {'save' if 'save' in low or 'saving' in low else 'check'}" if ability else "Athletics" if "Athletics" in names else names[0]


def newcomers(world, story_name: str, enemies: list[Enemy], text: str, *, cards: bool) -> list[dict]:
    """New enemies as the plan stores them. One person gets a card; a pack of wolves doesn't."""
    out: list[dict] = []
    fighting = {f["id"] for f in world.fight.get("foes", [])}
    known = {_words(f["name"]) for f in world.fight.get("foes", [])}
    for e in enemies:
        name = " ".join(e.name.split())
        if not name or _words(name) in ("me", "you", "player", _words(story_name)):
            continue
        key = meet(world, name)
        if key:
            person = world.characters[key]
            if key in fighting or not person.alive or person.companion or fallen(world, person) or any(o["id"] == key for o in out):
                continue
            stats = world.stats_of(person) or engine(world).stats_for(person.name, person.role, person.threat or e.threat)
            out.append({"id": key, "name": person.name, "threat": person.threat or e.threat, "stats": stats.model_dump(), "card": True})
            continue
        base = re.sub(r"s$", "", _words(name)) if e.count > 1 else _words(name)
        if any(re.sub(r" \d+$", "", k) in (base, _words(name)) for k in known):
            continue  # already in the fight
        if not any(w[:3] in text for w in plain(name).split() if len(w) > 2):  # "wolf" and "wolves"
            continue
        like = Person(name=name, threat=e.threat)
        if world._atlas:
            world._atlas.numbers(world, like)
        stats = (world.stats_of(like) or engine(world).stats_for(name, "", like.threat)).model_dump()
        shown = name[:1].upper() + name[1:]
        for i in range(e.count):
            out.append({"id": new_id(), "name": f"{shown} {i + 1}" if e.count > 1 else shown, "threat": e.threat, "stats": stats, "card": cards and e.count == 1})
        known.add(base)
    # Two bandits at one fire: attack "Heavyset bandit" and "Thin bandit" joins in. "Orrin Vale" has no such kind.
    kinds = {f["name"].split()[-1] for f in out if f["card"] and " " in f["name"] and f["name"].split()[-1].islower()}
    for key, person in world.characters.items():
        if person.name.split()[-1:] and person.name.split()[-1] in kinds and person.here and person.alive and not person.companion and key not in fighting \
                and not any(o["id"] == key for o in out) and not fallen(world, person):
            out.append({"id": key, "name": person.name, "threat": person.threat, "stats": (world.stats_of(person) or engine(world).stats_for(person.name, person.role, person.threat)).model_dump(), "card": True})
    return out[:12]


def fallen(world, person) -> bool:
    return bool(stats := world.stats_of(person)) and stats.hp == 0


def everyone(world, story_name: str, foes: list[dict]) -> list[tuple[str, str]]:
    """(id, name) of all who can be aimed at, enemies first."""
    out = [(f["id"], f["name"]) for f in [*foes, *world.fight.get("foes", [])]]
    out += [(k, p.name) for k, p in world.characters.items() if p.here and p.alive and p.companion]
    return [*out, ("player", story_name)]


def pick(who: list[tuple[str, str]], name: str, wide=False) -> list[str]:
    """`wide`: what reaches several takes everyone the name fits, so "goblin" means all of them."""
    wanted = _words(name)
    if wanted in ("me", "myself", "self", "you", "player"):
        return ["player"]
    exact = [i for i, n in who if _words(n) == wanted]
    if exact:
        return exact[:1]
    stem = re.sub(r"(es|s)$", "", wanted)
    close = [i for i, n in who if wanted and (wanted in _words(n) or _words(n) in wanted or (stem and stem in _words(n)))]
    return close if wide or wanted.endswith("s") or wanted.startswith(("all ", "both ")) else close[:1]


def clicked(world, story_name: str, shown: dict, uses: list[dict]) -> dict:
    """A plan from the actions window. Only what is listed there can be used."""
    ids = {a["id"] for a in shown["actions"]} | {"check"}
    keep = {"id", "targets", "slot", "riders", "type", "ability", "option", "form", "spell", "amount", "item", "weapon", "offhand", "ritual", "skill", "dc", "edge", "times"}
    out = [{k: v for k, v in u.items() if k in keep} for u in uses if u.get("id") in ids]
    for u in out:
        if u["id"] == "check":
            u["skill"], u["dc"] = skill_name(shown, str(u.get("skill", ""))), int(u.get("dc") or engine(world).DIFFICULTY["medium"])
    return {"uses": out, "foes": [], "ends": ""}


def needs_enemy(world, shown: dict, uses: list[dict]) -> bool:
    kinds = {a["id"]: a.get("target") for a in shown["actions"]}
    return not world.fight and any(kinds.get(u["id"]) in ("enemy", "enemies", "foes") for u in uses)


def describe_uses(shown: dict, uses: list[dict], who: list[tuple[str, str]]) -> str:
    """What the player's turn says when they only clicked."""
    names, people = {a["id"]: a for a in shown["actions"]}, dict(who)
    parts = []
    for u in uses:
        a = names.get(u["id"])
        if u["id"] == "check":
            parts.append(f"I try something that takes {u['skill']}")
            continue
        if not a:
            continue
        at = [people[t] for t in u.get("targets", []) if t in people and t != "player"]
        verb = {"attack": "I attack with", "offhand": "I strike again with", "spell": "I cast", "item": "I use", "power": "I reach for the Force and use"}.get(a["kind"], "I use")
        if a["id"].startswith("ability:hack:"):
            verb = "I hack with the program"
        name = a["name"].partition(": ")[2] if a["kind"] in ("offhand", "item") or a["id"].startswith("ability:hack:") else a["name"]
        extras = [r["name"].lower() for r in a.get("riders") or [] if any(x.partition("@")[0] == r["id"] for x in u.get("riders", []))]
        parts.append(f"{verb} {name if a['kind'] in ('spell', 'power') else name.lower()}" + (f" on {', '.join(at)}" if at else "") + (f", adding {', '.join(extras)}" if extras else ""))
    return ". ".join(parts) + "." if parts else "I hold my ground."


def bring_in(world, plan: dict) -> list[tuple[str, str]]:
    """Single enemies get a card before the round starts. Returns (id, name) of the new ones."""
    made = []
    for f in plan["foes"]:
        if f.get("card") and f["id"] not in world.characters and world._atlas and f["id"] in world._atlas.cards:
            world._atlas.bring(world, f["id"])  # a retry of the turn in which they appeared
            made.append((f["id"], f["name"]))
        elif f.get("card") and f["id"] not in world.characters:
            world.characters[f["id"]] = Person(name=f["name"], here=True, location=world.location, card="pending", threat=f["threat"])
            made.append((f["id"], f["name"]))
        if person := world.characters.get(f["id"]):
            person.here, person.location = True, world.location
            if world.stats_of(person) is None:
                setattr(person.stats, world.rules_mode, engine(world).stats_for(person.name, person.role, f["threat"]))
    return made


def view(world, name: str) -> dict:
    """The actions window."""
    return engine(world).menu(engine(world).seat(world, name, Tape(random.Random(0))))


WOUND = re.compile(r"wound|shot|cut|bleed|arrow|hurt|injur|slash|stab|burn|knee|stagger|bruis", re.I)  # hit points say this already


def leave_settled(update, roll: dict, world) -> None:
    """The table already counted conditions and used-up things, so the record of the passage mustn't count them again."""
    fixed = lambda names: [n for n in names if not any(c in n.casefold() for c in engine(world).CONDITIONS)]  # noqa: E731
    update.conditions_gained = [c for c in fixed(update.conditions_gained) if not WOUND.search(c)]
    for person in update.people:
        if person.conditions is not None:
            person.conditions = [c for c in fixed(person.conditions) if not WOUND.search(c) and plain(c) != "down"]
    # A pack of goblins has no cards, whatever the passage calls each of them.
    pack = {re.sub(r" \d+$", "", _words(f["name"])) for f in [*roll["plan"]["foes"], *world.fight.get("foes", [])] if not f.get("card") and not f.get("person")}
    if pack:
        one_of_them = lambda n: any(k in _words(n) for k in pack) and not find_person(world, n)  # noqa: E731
        update.dealt_with_player = [p for p in update.dealt_with_player if not one_of_them(p.name)]
        update.people = [p for p in update.people if not one_of_them(p.name)]
    spent = [plain(n) for n in roll.get("spent", [])]
    update.items_lost = [i for i in update.items_lost if not any(plain(i.name) in s or s in plain(i.name) for s in spent)]
    made = {w[:5] for n in roll.get("made", []) for w in plain(n).split() if len(w) > 3}  # "Goodberry", "goodberries"
    update.items_gained = [i for i in update.items_gained if not made & {w[:5] for w in plain(i.name).split()}]


INWARD = r"(?:in|into|inside|through|from|around|down|up|over|out)"
COMING = rf"(?:arriv(?:es?|ed|ing)|reinforc\w+|join(?:s|ed|ing)? (?:the|them|him|her|his|in)|(?:burst|storm|r[au]n|rush|charg|c[oa]m|step|strid|strod|hurr|emerg)\w*(?: \w+)? {INWARD})\b"


def arrives(name: str, kind: str, text: str) -> bool:
    """Does the story say that this is somebody who wasn't there yet? "Sergeant Voss arrives", "Another guard runs in. It is Voss."
    Only what it says plainly: whoever fights already also steps forward or comes closer."""
    parts = re.split(r"(?<=[.!?])\s+|\n+", QUOTE.sub(" ", text))
    called = "|".join(re.escape(w) for w in re.findall(r"[\w'’-]{3,}", name))
    if not called:
        return False
    between = r"(?:,? (?!as |when |while |until |before |after |and |to )[a-z'’-]+){0,3}?,? "
    himself = re.compile(rf"\b(?:{called})\b{between}(?:arriv(?:es?|ed|ing)|join(?:s|ed|ing)? (?:the fight|them|the others|his|her))\b")
    one_more = re.compile(rf"\b(?:another|a new|a fresh|one more|an extra|a further) (?:[\w'’-]+ ){{0,3}}{re.escape(kind)}\b[^.!?]*?\b{COMING}", re.I)
    for i, part in enumerate(parts):
        if himself.search(part) or one_more.search(part) and re.search(rf"\b(?:{called})\b", " ".join(parts[i:i + 2])):
            return True
    return False


def recognise(world, before: set[str], text: str = "") -> None:
    """The story gave one of the nameless enemies a name: "Imperial guard 2" is Sergeant Krell. Without this he would join the fight a second time.
    `before`: who was on record when the reply began. `text`: what was told since; whoever arrives in it is somebody else."""
    foes = world.fight.get("foes", [])
    for key, person in world.characters.items():
        if key in before or not person.here or not person.alive or person.companion or person.relationship > 0 or any(f["id"] == key for f in foes):
            continue
        about = _words(f"{person.name} {person.role} {person.about}").split()
        for f in foes:
            kind = re.sub(r" \d+$", "", _words(f["name"])).split()[-1:]
            if f.get("person") or not kind or not {kind[0], re.sub(r"s$", "", kind[0])} & set(about):
                continue
            if arrives(person.name, re.sub(r"s$", "", kind[0]), text):
                break
            person.stats = person.stats.model_copy(update={world.rules_mode: NpcStats(**f["stats"])})
            person.threat = f.get("threat") or person.threat
            f.pop("stats")
            f.update(id=key, person=key, name=person.name)
            break


# --- telling the narrator ---

NUMBERS = re.compile(r" for \d+(?= \w)| for \d+(?=[,.]|$)|: \d+ hit points|(?<=regains )\d+ (?=hit points)|(?<=gains )\d+ (?=temporary)|(?<=deals )\d+ |: \d+ body points| \(\d+ of \d+\)| \(\d+ damage against \d+\)")
# Without its number, "hits Rowan with the mace for 0 damage" would read like any other hit.
TYPED = re.compile(r" for \d+ ([a-z][a-z, ]*) damage")
NO_HARM = re.compile(r" for 0(?: [a-z, ]*?damage)?(?=[,.:;]|$)")


def health(b: dict) -> str:
    return state(b["hp"] / max(1, b["max_hp"]))


def tell(roll: dict, name: str) -> str:
    lines, held = [], False
    for e in roll["events"][:40]:
        line = e["text"]
        if not e.get("story"):
            line, none = NO_HARM.subn(", but it does no harm", line)
            line = TYPED.sub(r" and does \1 damage", line)
            line, held = NUMBERS.sub("", line), held or bool(none or e.get("held"))
        if e.get("share"):
            line += f" ({how_bad(e['share'])}" + (f"; {e['who_hit']} is now {state(e['left'])})" if e.get("left") and e.get("who_hit") else ")")
        if e.get("roll") and "helped" in e["roll"]:
            line += f" (helped by {', '.join(e['roll']['helped']).lower()})"
        lines.append(line.strip().rstrip("."))
    parts = ["In this order: " + "; ".join(lines) + "." if lines else "Nothing changes."]
    if any("can't do that" in e["text"] for e in roll["events"]):
        parts.append("What can't be done didn't happen and touches nobody: tell that the attempt comes to nothing, without a hit or a miss.")
    if any("roll" in e and re.search(r"\b(?:attacks|hits|misses|strikes)\b", e["text"]) for e in roll["events"]):
        parts.append("Let the reader see for every attack whether it lands, what stops it or lets it through, and what it does to them, just as given here.")
    if held:
        parts.append("A hit that was stopped or does no harm leaves no wound, burn or blood: tell what stopped it, not how it goes into the flesh.")
    if any(e["text"].startswith("There is nobody left to attack") for e in roll["events"]):
        parts.append("That attack finds nobody: no shot or blow of it lands on anyone.")
    if roll.get("damage_taken") and roll["hp"] >= roll["max_hp"]:
        parts.append(f"{name} is shaken, but has no lasting wound.")
    elif roll.get("damage_taken"):
        parts.append(f"{name} is now {health(roll)}.")
    elif roll["hp"]:
        parts.append(f"{name} takes no injury.")
    if roll.get("standing"):
        parts.append("Still fighting against them: " + ", ".join(f"{f['name']} ({health(f)})" for f in roll["standing"]) + ".")
    elif any(e.get("down") for e in roll["events"]):
        parts.append("No enemy is left standing. Those who went down are dead or out cold, as fits the blow.")
    if roll.get("bystanders"):
        parts.append(f"Also here, untouched by any of this: {', '.join(roll['bystanders'])}.")
    if roll.get("ended"):
        parts.append("The fight is over: the others let them go or are left behind.")
    if roll["hp"] == 0 and not roll.get("defeat"):
        parts.append(f"{name} lies unconscious.")
    return " ".join(parts)
