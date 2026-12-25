"""Bonds and everyday life: friendship, romance and slice of life beside any rule set, when a story wants them.

A model names what happened: which moment, with whom, and whether it touched a like, a dislike or a line. Code decides
what that changes. Nothing here can make somebody agree to something, and nothing here asks a model.
The numbers and texts are in bonds.json. Closeness is the relationship number every person has anyway.
"""
import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field

DATA = json.loads(Path(__file__).with_name("bonds.json").read_text(encoding="utf-8"))
STAGES = {s["id"]: s for s in DATA["stages"]}
FRIENDS = [s for s in DATA["stages"] if s["line"] == "friend"]
ROMANCE = [s for s in DATA["stages"] if s["line"] == "romance"]
ACTIVITIES = {a["id"]: a for a in DATA["activities"]}
EVENTS = {e["id"]: e for e in DATA["events"]}
ENERGY, PARTS = DATA["day"]["energy"], DATA["day"]["parts"]
CHANCE = {"off": 0, "few": DATA["day"]["event_chance"], "many": 2 * DATA["day"]["event_chance"]}
PACES = list(DATA["pace"])
ADULT = 18
A_REPLY = 3  # moments counted for one person in one reply
Track = Annotated[int, Field(ge=0, le=100)]

Kind = Literal["company", "fun", "listen", "open_up", "help", "gift", "compliment", "stand_up", "danger", "keep_word", "make_up", "flirt", "date", "tender",
               "neglect", "quarrel", "hurt", "break_word", "lie", "pressure", "betray"]
Mood = Literal["calm", "happy", "playful", "tender", "proud", "hopeful", "tired", "worried", "lonely", "sad", "ashamed", "jealous", "angry", "hurt"]
Activity = Literal["work", "chores", "cook", "market", "cafe", "walk", "visit", "invite", "favour", "care", "make_gift", "practise", "build", "study", "play", "music",
                   "outing", "quiet_evening", "letter", "rest"]


# --- what is saved ---


class Social(BaseModel):
    """What someone is like in friendship and love. Part of who they are; no roll changes it."""

    open_to: Literal["friendship", "romance"] = "friendship"
    drawn_to: str = ""
    pace: Literal["", "slow", "steady", "quick"] = ""
    likes: list[str] = []
    dislikes: list[str] = []
    lines: list[str] = []
    family: bool = False  # related to the player's character


class Tie(BaseModel):
    """How someone stands with the player's character, beside the relationship number."""

    trust: Track = DATA["tracks"]["trust"]["start"]
    attraction: Track = 0
    tension: Track = 0
    stage: Literal["stranger", "acquaintance", "friend", "close", "family"] = "stranger"
    romance: Literal["", "dating", "couple", "committed"] = ""
    mood: Mood = "calm"
    grudges: list[str] = []
    first_day: int = 1
    last_day: int = 1
    answered: dict[str, int] = {}  # step -> the day they last said no to it
    today: list[str] = []  # kinds of moments in this scene
    gained: float = 0  # closeness won in this scene
    scene: str = ""


class Project(BaseModel):
    name: str
    segments: Annotated[int, Field(ge=1, le=40)] = 6
    done: Annotated[int, Field(ge=0)] = 0
    worked: str = ""  # the part of the day it last moved


class Happening(BaseModel):
    id: str
    what: str
    person: str = ""  # id of who it is about
    left: int = 2  # replies it still waits for


class Life(BaseModel):
    energy: Annotated[int, Field(ge=0, le=ENERGY)] = ENERGY
    projects: list[Project] = []
    did: list[str] = []  # activities already counted in this part of the day
    did_in: str = ""  # which part that is
    part: str = ""  # the last one in which something small could come up
    event: Happening | None = None
    seen: dict[str, int] = {}  # event -> the day it came up


# --- the rules ---


@dataclass
class Bond:
    age: int | None = None  # of the other person
    player_age: int | None = None
    open_to_romance: bool = False
    family: bool = False
    pace: str = "steady"
    closeness: int = 0
    trust: int = 10
    attraction: int = 0
    tension: int = 0
    romance: str = ""  # id of the romantic stage both agreed on
    mood: str = "calm"
    grudges: list[str] = field(default_factory=list)
    first_day: int = 1
    last_day: int = 1
    answered: dict = field(default_factory=dict)
    today: list[str] = field(default_factory=list)
    gained: float = 0


def romance_possible(b: Bond) -> bool:
    """Both known to be adults, not family, and open to it. An unknown age counts as no."""
    return bool(b.open_to_romance and not b.family and (b.age or 0) >= ADULT and (b.player_age or 0) >= ADULT)


def grade(rules: str, roll: dict | None, kind: str) -> str:
    """How well a moment went. Without a roll that fits it, it went well."""
    asks = DATA["moments"][kind]["asks"]
    if not roll or not asks or not roll.get("skill") or roll.get("total") is None or not roll.get("target"):
        return "good"
    if roll["skill"].casefold() not in (s.casefold() for s in DATA["skills"][asks][rules]):
        return "good"
    outcome = roll.get("outcome", "")
    if rules == "pf2e" or outcome.startswith("critical"):
        return {"critical success": "great", "success": "good", "critical failure": "bad"}.get(outcome, "mixed")
    great, good, mixed = DATA["margins"][rules]
    margin = roll["total"] - roll["target"]
    return "great" if margin >= great else "good" if margin >= good else "mixed" if margin >= mixed else "bad"


def missing(b: Bond, stage: dict, day: int) -> int:
    """How many points are missing for a stage."""
    short = sum(max(0, (stage[k] or -100) - getattr(b, k)) for k in ("closeness", "trust", "attraction"))
    short += max(0, b.tension - (100 if stage["max_tension"] is None else stage["max_tension"]))
    return short + max(0, stage["days"] - (day - b.first_day)) * 2


def meets(b: Bond, stage: dict, day: int) -> bool:
    return missing(b, stage, day) == 0


def friend_stage(b: Bond, day: int, now: str = "stranger") -> str:
    """The stage of the friendship. `now`: where it stood; a stage already reached is kept through small setbacks."""
    reached = [s["id"] for s in FRIENDS if meets(b, s, day)][-1]
    order = [s["id"] for s in FRIENDS]
    for held in reversed(order[: order.index(now) + 1]):
        need, slack = STAGES[held], DATA["drop"]["below"]
        if all(getattr(b, k) >= (need[k] or -100) - (slack if need[k] else 0) for k in ("closeness", "trust")) and b.tension <= (need["max_tension"] or 100) + 2 * slack:
            return max(held, reached, key=order.index)
    return reached


def _add(b: Bond, key: str, amount: float) -> int:
    low, high = DATA["tracks"][key]["min"], DATA["tracks"][key]["max"]
    floor = DATA["grudge_floor"] * len(b.grudges) if key == "tension" else low
    before = getattr(b, key)
    if key != "tension" and amount > 0 and before > 0:
        amount *= 1 - before / 160  # it takes more to move a deep bond
    after = max(min(floor, max(before, floor)), low, min(high, before + round(amount)))
    setattr(b, key, after)
    return after - before


def moment(b: Bond, kind: str, day: int, how: str = "good", taste: str = "", crosses_line: bool = False) -> dict:
    """What a moment between them changes. `taste`: "likes", "dislikes" or ""."""
    if crosses_line:
        return wrong(b, "pressure", day, "a line was crossed")
    m, pace, mood = DATA["moments"][kind], DATA["pace"][b.pace], DATA["moods"][b.mood]
    b.last_day = day
    if kind in DATA["romantic"] and not romance_possible(b):
        return {"tension": _add(b, "tension", 2), "note": "not interested in romance"}
    times = min(b.today.count(kind), 2)
    b.today.append(kind)
    good = DATA["grades"][how] > 0
    factor = DATA["grades"][how] * DATA["repeat"][times] * pace["factor"] * (DATA["taste"].get(taste, 1) if good else 1)
    out = {}
    close = m["closeness"] * factor * (mood["closeness"] if factor > 0 else 1)
    if close > 0:
        close = min(close, max(0, pace["scene"] - b.gained))
        b.gained += close
    out["closeness"] = _add(b, "closeness", close)
    out["trust"] = _add(b, "trust", m["trust"] * factor)
    if romance_possible(b) and (kind in DATA["romantic"] or b.attraction > 0 or b.closeness >= 15):
        out["attraction"] = _add(b, "attraction", m["attraction"] * factor)
    if kind == "make_up" and DATA["grades"][how] >= 1 and b.grudges:
        out["forgiven"] = b.grudges.pop(0)
    if factor > 0:
        out["tension"] = _add(b, "tension", m["tension"] * factor * (mood["tension"] if m["tension"] > 0 else 1))
    elif factor < 0:
        out["tension"] = _add(b, "tension", 4 * mood["tension"])
    return {k: v for k, v in out.items() if v}


def wrong(b: Bond, kind: str, day: int, what: str = "") -> dict:
    w = DATA["wrongs"][kind]
    b.last_day = day
    deep = 1.25 if b.closeness >= 50 and w["grudge"] else 1  # it hurts more from someone close
    if w["grudge"]:
        b.grudges = [*b.grudges, what or w["name"].lower()][-DATA["grudge_max"]:]
        b.mood = "hurt"
    out = {"closeness": _add(b, "closeness", w["closeness"] * deep), "trust": _add(b, "trust", w["trust"] * deep),
           "attraction": _add(b, "attraction", w["attraction"] * deep) if b.attraction else 0, "tension": _add(b, "tension", w["tension"] * deep)}
    return {k: v for k, v in out.items() if v}


def due(b: Bond) -> str:
    """The next romantic step there is, or an empty string at the last one."""
    order = ["", *(s["id"] for s in ROMANCE), ""]
    return order[order.index(b.romance) + 1]


def answer(b: Bond, stage_id: str, day: int) -> str:
    """What they would say now if the player asked for this step: "yes", "not yet", "no" or "pressed". Never a roll."""
    if stage_id in b.answered and day - b.answered[stage_id] < DATA["asking"]["wait_days"]:
        return "pressed"
    if not romance_possible(b) or stage_id != due(b):
        return "no"
    short = missing(b, STAGES[stage_id], day)
    return "yes" if not short else "not yet" if short <= DATA["slack"] else "no"


def ask(b: Bond, stage_id: str, day: int) -> str:
    said = answer(b, stage_id, day)
    if said == "pressed":
        wrong(b, "pressure", day, "asked again too soon after a no")
    elif said == "yes":
        b.romance = stage_id
    else:
        b.answered[stage_id] = day
        _add(b, "tension", DATA["asking"]["not_yet_tension" if said == "not yet" else "no_tension"])
    return said


ASKED_OUT = re.compile(r"\bask(?:ed|s|ing)?\b.{0,40}\b(?:out|date|dating|be together)\b|\binvit\w+\b.{0,40}\bdate\b", re.I)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower()) if len(w) > 3}


def misread(b: Bond, m, day: int, asking: bool, names: str = "") -> bool:
    """A "wrong" that is only the question itself, or an old wrong they bring up in their answer to it. The model takes both for new ones.
    asking: the step is on record with this reply, and its own rules say whether it was too soon."""
    if m.kind not in ("hurt", "pressure"):
        return False
    if ASKED_OUT.search(m.what):
        return asking or not any(day - d < DATA["asking"]["wait_days"] for d in b.answered.values())
    new = _words(m.what) - _words(names)
    return asking and bool(new) and any(len(new & _words(old)) * 2 >= len(new) for old in b.grudges)


def offers(b: Bond, day: int) -> str:
    """The step they would suggest themselves, or an empty string."""
    step = due(b)
    return step if step and romance_possible(b) and not b.grudges and answer(b, step, day) == "yes" and meets(b, STAGES[step], day) else ""


def wavers(b: Bond) -> bool:
    """Do they want to end or change what the two have? The story decides what comes of it."""
    if not b.romance:
        return False
    need, drop = STAGES[b.romance], DATA["drop"]["below"]
    return not romance_possible(b) or any(getattr(b, k) < need[k] - drop for k in ("closeness", "trust", "attraction")) or b.tension > need["max_tension"] + 2 * drop


def next_day(b: Bond, day: int, stage: str = "stranger") -> None:
    """Call once for each new day."""
    b.mood = DATA["moods"][b.mood]["fades_to"] or "calm"
    _add(b, "tension", -DATA["calming_per_day"])
    apart = DATA["apart"]
    if day - b.last_day > apart["after_days"]:
        held = STAGES[b.romance or friend_stage(b, day, stage)]
        for key in ("closeness", "attraction"):
            if (now := getattr(b, key)) > (held[key] or 0) and now > 0:
                setattr(b, key, now - apart[f"{key}_per_day"])


# --- a person of the story ---

CHILD = re.compile(r"\b(child|kid|toddler|teen|teenager|teenage|schoolgirl|schoolboy|(little|young) (girl|boy))\b", re.I)
MEN, WOMEN = re.compile(r"\b(men|man|males?|boys?)\b", re.I), re.compile(r"\b(women|woman|females?|girls?)\b", re.I)
KIN = r"(?:step|half|foster|grand)?-?(?:mother|father|mum|mom|dad|parent|sister|brother|sibling|twin|daughter|son|child|aunt|uncle|cousin|niece|nephew|grandma|grandpa|granny)"


def on(world) -> bool:
    return bool(world.house("bonds.on", ""))


def romance_on(world) -> bool:
    return world.house("bonds.romance", "open") == "open" and world.house("writing.romance", "allowed") != "none"


def player_age(world) -> int | None:
    """The lowest number in what the player wrote, so "300, looks 17" is no adult."""
    numbers = [int(n) for n in re.findall(r"\d+", world.player.age)]
    return min(numbers) if numbers else None


def related(world, person) -> bool:
    """Family of the player's character, by their card or by its words."""
    if person.social and person.social.family:
        return True
    name = re.escape(world.house("name", "").split(" ")[0] or "the player")
    whose = rf"(?:the player(?:'s| character's|'s character's)|player's|{name}(?:'s|’s)|your)"
    text = f"{person.role}. {person.about}. {person.name}. {'. '.join(person.aliases)}"
    return bool(re.search(rf"\b{whose}\s+(?:\w+\s+)?{KIN}\b|\b{KIN} (?:of|to) (?:the player|{name}|you)\b", text, re.I))


def could_love(world, person) -> bool:
    """Open to romance with this very character?"""
    social = person.social
    if not romance_on(world) or not social or social.open_to != "romance" or CHILD.search(f"{person.role} {person.looks}"):
        return False
    pronouns = {w for w in re.findall(r"\w+", world.player.pronouns.casefold())}
    men, women = bool(MEN.search(social.drawn_to)), bool(WOMEN.search(social.drawn_to))
    return not (men and not women and pronouns & {"she", "her"} or women and not men and pronouns & {"he", "him"})


def tie_of(world, person) -> Tie:
    """Their bond, made from the relationship when the rules came into the story later than they did."""
    if person.bond:
        return person.bond
    known = max(0, person.relationship)
    first = 1 if person.meetings and not person.meetings[0].startswith(f"Day {world.day},") else world.day
    return Tie(trust=min(100, DATA["tracks"]["trust"]["start"] + known * 3 // 4), first_day=first, last_day=world.day)


def read(world, person, tie: Tie | None = None) -> Bond:
    tie = tie or tie_of(world, person)
    social = person.social
    shift = PACES.index(social.pace) - 1 if social and social.pace else 0
    pace = PACES[max(0, min(2, PACES.index(world.house("bonds.pace", "steady")) + shift))]
    return Bond(age=person.age, player_age=player_age(world), open_to_romance=could_love(world, person), family=related(world, person), pace=pace, closeness=person.relationship,
                **{k: v if not isinstance(v, (list, dict)) else v.copy() for k, v in tie if k not in ("stage", "scene")})


def keep(world, person, b: Bond, tie: Tie) -> None:
    """Puts what the rules worked out back on the card."""
    person.relationship = b.closeness
    values = {k: getattr(b, k) for k in Tie.model_fields if k not in ("stage", "scene")}
    person.bond = Tie(**values, stage=friend_stage(b, world.day, tie.stage), scene=tie.scene)


def part_of(world) -> str:
    """Which part of which day it is, such as "3/evening"."""
    hour = world.minutes // 60
    return f"{world.day - (hour < 5)}/{PARTS[3 if hour >= 22 or hour < 5 else 2 if hour >= 17 else 1 if hour >= 12 else 0]}"


def begin(world, person) -> tuple[Bond, Tie]:
    """Their bond, ready for what this passage brings. A new scene starts the counting anew."""
    tie = tie_of(world, person).model_copy(deep=True)
    if tie.scene != (scene := f"{part_of(world)}/{world.location}"):
        tie.scene, tie.today, tie.gained = scene, [], 0
    return read(world, person, tie), tie


# --- words ---

def _level(value: int, words: tuple[tuple[int, str], ...]) -> str:
    return next((w for low, w in words if value >= low), "")


TRUST = ((70, "trusts {} completely"), (45, "trusts {}"), (25, "trusts {} a little"), (6, "is still careful with {}"), (0, "doesn't trust {}"))
ATTRACTION = ((70, "is in love with {}"), (45, "is strongly drawn to {}"), (20, "is drawn to {}"), (0, ""))
TENSION = ((65, "close to breaking"), (35, "much tension"), (15, "some tension"), (0, ""))
COLD = ((0, ""), (-15, "cool towards {}"), (-50, "dislikes {}"), (-100, "hates {}"))
STEPS = {"dating": "to start seeing each other", "couple": "to be a couple", "committed": "to bind themselves for good"}
ANSWERS = {"yes": "yes", "not yet": "not yet, but warmly", "no": "no, in their own way", "pressed": "no, and would feel pressed, because they answered this only days ago"}


def _them(words: str, who: str) -> str:
    return words.format(who)


def line(world, person, player: str = "the player") -> str:
    """How things stand between them, for the narrator. No numbers."""
    b, day = read(world, person), world.day
    tie = tie_of(world, person)
    possible = romance_possible(b)
    stage = friend_stage(b, day, tie.stage)
    said = [f"{STAGES[stage]['name']} to {player}" if stage != "family" else f"Like family to {player}"]
    if b.romance:
        said = [f"{STAGES[b.romance]['name']}, this person and {player}"]
    said += [_them(w, "them") for w in (_level(b.closeness, COLD), _level(b.trust, TRUST), _level(b.attraction, ATTRACTION) if possible else "") if w]
    if tense := _level(b.tension, TENSION):
        said.append(tense)
    out = f" {', '.join(said)}."
    if b.grudges:
        out += f" Still holds against {player}: {'; '.join(b.grudges[-3:])}."
    if b.mood != "calm":
        out += f" Mood: {b.mood}."
    if wavers(b):
        out += " Wants to end or change what the two have, and will say so."
    elif possible and (step := due(b)):
        if offers(b, day):
            out += f" May suggest {STEPS[step]} when the moment is right."
        elif b.attraction >= 20 or b.closeness >= 30 or step in b.answered:
            out += f" If asked {STEPS[step]}, would say {ANSWERS[answer(b, step, day)]}."
    if not possible:
        never = b.family or not ((b.age or 0) >= ADULT and (b.player_age or 0) >= ADULT) or CHILD.search(f"{person.role} {person.looks}")
        out += " No romance with them, ever: never hint at any." if never else " Not open to romance; turns it down."
    if social := person.social:
        for label, things in (("Likes", social.likes), ("Dislikes", social.dislikes), ("Lines nobody may cross", social.lines)):
            if things:
                out += f" {label}: {'; '.join(things[:3])}."
    return out


def life_line(world) -> str:
    """The player's day, and the small thing that may happen now."""
    if not (life := world.life):
        return ""
    out = {0: "The player's character is worn out and needs rest. ", 1: "The player's character is tired. "}.get(life.energy, "")
    if going := [p.name for p in life.projects if p.done < p.segments]:
        out += f"Projects of the player's character: {'; '.join(going)}. "
    if life.event and not world.fight_round and not (world.random_event and world.random_event.what):  # one thing at a time
        who = world.characters.get(life.event.person)
        out += f"A small everyday thing that may come up now, if it fits the scene; never force it: {life.event.what}" + (f" (This is about {who.name}.)" if who else "")
    return out.strip()


GUIDE = """## Bonds between people
How someone feels about the player's character stands in the notes. Show it in how they act, never as a number or a label.
- Feelings grow in small steps. Nobody goes further than their notes say, however well the player argues, and nobody is won by a roll, a gift or a favour.
- People have wishes, moods, plans and lines of their own. They may say no, change the subject or leave, and a no stands. Pushing on after a no does harm, and they show it.
- When the player asks someone to be together or to go a step further, answer as the notes say.
- Romance is only for adults whose age is known to be 18 or older, never for family. With anyone whose notes say there is none, write none."""
QUIET = "This is a quiet story of everyday life. No fights, monsters or attacks come up unless the player starts one. What matters is people, small events and choices."
NO_ROLL = "\nNever roll whether someone likes, forgives, desires or agrees to be with the player's character. A roll only says how well something difficult was said or done."


def shown(world) -> dict:
    """For the cards on the screen."""
    if not on(world):
        return {}
    people = {}
    for key, person in world.characters.items():
        b, tie = read(world, person), tie_of(world, person)
        possible = romance_possible(b)
        young = [n for n, a in (("their", b.age), ("your character's", b.player_age)) if a is None]
        why = "" if possible else "You are family." if b.family else "" if not could_love(world, person) else f"Romance needs {' and '.join(young)} age on the card." if young else "Romance is only for adults."
        people[key] = {"stage": STAGES[b.romance or friend_stage(b, world.day, tie.stage)]["name"], "trust": b.trust, "attraction": b.attraction if possible else None, "tension": b.tension, "mood": b.mood,
                       "grudges": b.grudges, "why_not": why, "words": [w[0].upper() + w[1:] for w in (
                           _them(_level(b.closeness, COLD), "you"), _them(_level(b.trust, TRUST), "you"), _them(_level(b.attraction, ATTRACTION), "you") if possible else "", _level(b.tension, TENSION)) if w]}
    return {"numbers": world.house("bonds.show", "words") == "numbers", "people": people, "part": part_of(world).split("/")[1]}


# --- what a model may report ---


class Moment(BaseModel):
    person: str = Field(description="Who it was with, by their recorded name")
    by: Literal["player", "both", "them"] = Field("player", description="Who did it: the player's character, both together, or only the other person")
    kind: Kind
    touches: Literal["", "likes", "dislikes", "line"] = Field("", description="Did it touch something their notes name as a like, a dislike or a line? Otherwise empty")
    what: str = Field(description="What the player did or shared with them, at most 10 words")


class Feeling(BaseModel):
    person: str
    mood: Mood


class Step(BaseModel):
    person: str
    step: Literal["dating", "couple", "committed", "apart"] = Field(description="dating: to start seeing each other; couple: to be together; committed: for good; apart: to end it")
    asked_by: Literal["player", "them"]
    agreed: bool = Field(description="Did the other one say yes in this passage?")


def _listed(group: dict) -> str:
    return "; ".join(f"{k} ({v['examples'][0].lower() + v['examples'][1:]})" for k, v in group.items())


REPORT = f"""
- moments: what passed between the player's character and one other person that would matter to that person, at most three for each. Usually one, often none. by says who did it: when Anna gives the player bread, that is them. Only what really happened in the passage, not what was planned or offered. Name the kind and nothing more; how much it changes is worked out elsewhere.
  Good ones: {_listed(DATA['moments'])}.
  Wrongs the player did to them: {_listed(DATA['wrongs'])}.
  A friendly no, a joke, a disagreement or asking someone out is no wrong, even at a bad moment. Two people talking about nothing special is company.
- moods: how each person who dealt with the player feels at the end of the passage. Leave out who is calm.
- steps: only when someone plainly asked to start seeing each other, to be a couple, to stay together for good, or ended it.
- activities: everyday things the player's character did in this passage, from this list: {', '.join(f"{a['id']} ({a['name'].lower()})" for a in DATA['activities'])}. Usually empty, always empty in a fight.
- project: the name of the player's own project on record they worked on, if any."""


class Reported(BaseModel):
    """What the world update holds besides, when a story plays with bonds."""

    moments: list[Moment] = []
    moods: list[Feeling] = []
    steps: list[Step] = []
    activities: list[Activity] = Field([], description="Usually empty")
    project: str = Field("", description="Usually empty")


# --- everyday life ---


def named(text: str) -> list[str]:
    """Activities picked in the app, which writes their name at the start of the message."""
    said = text.strip().casefold()
    return [k for k, a in ACTIVITIES.items() if re.match(rf"{re.escape(a['name'].casefold())}\b", said)]


def pass_days(world, before: int) -> None:
    """Moods fade and tension calms with each new day; the day begins with new strength."""
    if world.day <= before:
        return
    for person in world.characters.values():
        if person.bond and person.alive:
            tie = person.bond.model_copy(deep=True)
            b = read(world, person, tie)
            for day in range(max(before, world.day - 60) + 1, world.day + 1):
                next_day(b, day, tie.stage)
            keep(world, person, b, tie)
    if world.life:
        world.life.energy = ENERGY


def live(world, activities: list[str], project: str, together: bool, note) -> None:
    """Counts what the player did with the day. Each thing counts once in a part of the day."""
    life = world.life
    if life.did_in != (part := part_of(world)):
        life.did, life.did_in = [], part
    new = [a for a in dict.fromkeys(activities) if a not in life.did]
    life.did += new
    if new:
        life.energy = max(0, min(ENERGY, life.energy - sum(ACTIVITIES[a]["energy"] for a in new)))
        note(f"{', '.join(ACTIVITIES[a]['name'] for a in new)}: {life.energy} of {ENERGY} energy left today", character="player")
    going = [p for p in life.projects if p.done < p.segments]
    wanted = project.strip().casefold()
    # Without a name, work on "a project" means the only one there is.
    mine = [p for p in going if wanted and (p.name.casefold() in wanted or wanted in p.name.casefold())] or (going if len(going) == 1 and any(ACTIVITIES[a]["segments"] for a in new) else [])
    if mine and mine[0].worked != part:
        plan = mine[0]
        plan.worked, plan.done = part, min(plan.segments, plan.done + (2 if together and "build" in life.did else 1))  # two people move a shared plan twice as fast
        note(f"{plan.name}: finished" if plan.done == plan.segments else f"{plan.name}: {plan.done} of {plan.segments} steps", character="player")


def happen(world, dice: random.Random) -> None:
    """With each new part of the day something small may come up. It waits for a reply or two, then it has passed."""
    life = world.life
    if life.event:
        life.event.left -= 1
        if life.event.left <= 0:
            life.event = None
    part, first = part_of(world), not life.part
    if life.part == part:
        return
    life.part = part
    if first or world.fight_round or world.fight or world.house("world.random_events", "on") == "off" or dice.random() >= CHANCE[world.house("bonds.events", "few")]:
        return
    people = {k: p for k, p in world.characters.items() if p.alive and p.bond}
    ranks, love = [s["id"] for s in FRIENDS], [s["id"] for s in ROMANCE]
    home = bool(re.search(r"\b(home|house|flat|apartment|cottage|kitchen|room|cabin|quarters)\b", world.location, re.I))
    ready = []
    for id_, e in EVENTS.items():
        if id_ in life.seen and world.day - life.seen[id_] < DATA["day"]["same_event_after_days"] or e["fits"] == "home" and not home:
            continue
        # The closest bond an event asks for, whether by who it is about or by when it fits.
        steps = [x for x in (e["who"], e["fits"]) if x in love or x == "romance"]
        friends = [x for x in (e["who"], e["fits"]) if x in ranks and x != "stranger"]
        if steps:
            low = max(love.index(x) if x in love else 0 for x in steps)
            fits = [k for k, p in people.items() if p.bond.romance and love.index(p.bond.romance) >= low and romance_possible(read(world, p))]
        elif friends:
            low = max(map(ranks.index, friends))
            fits = [k for k, p in people.items() if ranks.index(p.bond.stage) >= low]
        else:
            ready.append((id_, ""))
            continue
        near = [k for k in fits if people[k].here] or fits
        if near:
            ready.append((id_, near[dice.randrange(len(near))]))
    if ready:
        id_, who = ready[dice.randrange(len(ready))]
        life.event, life.seen[id_] = Happening(id=id_, what=EVENTS[id_]["what"], person=who), world.day
