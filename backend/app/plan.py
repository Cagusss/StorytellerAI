"""What is planned behind the scenes, and what of it the narrator is told. Written by ahead.py while the player reads.

A plan is about the world, never about what the player's character does. It is saved with every turn like the rest of the
world, so undo and retry restore it.
"""
import re
from collections import Counter
from typing import Literal

from pydantic import BaseModel


class Force(BaseModel):
    """Someone or something that acts by itself if nobody stops it."""

    name: str
    wants: str = ""
    because: str = ""
    next_steps: list[str] = []
    done: int = 0  # how many of the steps have happened

    @property
    def next(self) -> str:
        return self.next_steps[self.done] if self.done < len(self.next_steps) else ""


class Thread(BaseModel):
    """Something the story has set up and still owes an answer."""

    setup: str
    answer: str = ""
    show_when: str = ""
    status: Literal["open", "answered", "dropped"] = "open"
    passing: bool = False  # the narrator dropped it by the way; nobody planned it
    last: int | None = None  # how many replies the story had when it last came up


class StoryPlan(BaseModel):
    question: str = ""  # what the story is about
    truth: str = ""  # what is really going on
    forces: list[Force] = []
    threads: list[Thread] = []
    ties: list[str] = []  # who has what to do with it
    grounded: bool = False  # made with the world's own facts in view; plans of before weren't

    @property
    def open(self) -> list[Thread]:
        return [t for t in self.threads if t.status == "open"]


class ScenePlan(BaseModel):
    place: str = ""  # where the story was when it was planned
    at_stake: str = ""
    people_want: list[str] = []
    beats: list[str] = []  # what may happen next, each with its cause
    told: list[str] = []  # the beats that have happened
    toward: str = ""  # what matters that it moves closer to
    about: str = ""  # what the clue is about, in the words of a player who asks for it
    clue: str = ""  # what the player learns, in plain words
    found: str = ""  # the clue once it was told
    since: int = 0  # how many replies the story had when the clue was new
    carried: int = 0  # how many scenes have passed it on
    ends: list[str] = []  # one of these is enough
    ends_when: str = ""  # the same in plans of before
    at: int = 0  # how many replies the story had
    over: bool = False


    @property
    def endings(self) -> list[str]:
        return self.ends or [self.ends_when] * bool(self.ends_when)


def went_after(scene: ScenePlan, turns: list[dict], names: list[str]) -> int:
    """How often the player has asked or looked for what the clue is about, since it was planned. Names of people prove nothing."""
    from .memory import words  # it needs the world, and the world needs this file
    wanted = words(scene.about) - words(" ".join(names)) or words(scene.about)
    count = tries = 0
    for t in turns:
        count += t["kind"] == "narrator"
        tries += t["kind"] in ("do", "say") and count >= scene.since and bool(wanted & words(t["text"]))
    return tries


THREADS = 5
RIDDLES = 3  # a new one is taken up only while fewer are open
ROOM = 1500  # characters of the plan the narrator is told, about 400 tokens


def notes(world, values, player: str = "", turns: list[dict] = ()) -> str:
    """The part of the plan that matters now, never the whole truth: a narrator who knows it tells it too early."""
    lines, scene, due = [], world.scene, ""
    if values["world.plan"] != "off" and not world.fight_round:
        if world.plan and values["world.plan"] == "full" and world.plan.question:
            lines += [f"What the whole story is about: {world.plan.question}"]
        if scene and not scene.over and scene.place == world.location:
            if scene.clue:
                about = f" about {scene.about}" if scene.about else ""
                if went_after(scene, turns, [player, *(p.name for p in world.characters.values())]) > 1:
                    due = f"\nThe player has gone after this more than once. Tell it in this reply, in plain words, whole and without a new riddle{about}: {scene.clue}"
                else:
                    lines.append(f"Can be found out here{about}. Tell it outright as soon as the player looks or asks: {scene.clue}")
            lines += [f"At stake here: {scene.at_stake}"] if scene.at_stake else []
            lines += [f"What people here want: {' / '.join(scene.people_want[:4])}"] if scene.people_want else []
            lines += [f"May happen next, at most one of them in a reply: {' / '.join(scene.beats[:3])}"] if scene.beats else []
        if world.plan and values["world.plan"] == "full":
            step = next((f"{f.name}: {f.next}" for f in world.plan.forces if f.next), "")
            lines += [f"Under way, and noticed only through its signs: {step}"] if step else []
    text = "\n".join(lines)
    if len(text) > ROOM:
        text = text[:ROOM].rsplit(" ", 1)[0] + "…"
    if text:
        text = ("\nPlanned behind the scenes. These are possibilities, not orders: what the player does comes first. "
                f"Use what fits, show it through events, and never say that it was planned. {player or 'The player character'} takes no part in it until the player says so:\n{text}")
    text += due  # this one is no mere possibility
    if values["world.matter_beside"]:
        from .matter import reminder  # it needs the world, and the world needs this file
        text += reminder(world, turns[-1]["text"] if turns and turns[-1]["kind"] in ("do", "say", "story") else "")
    if world.already and values["world.check"]:
        text += "\nAlready happened, and doesn't happen again; go on from there: " + " ".join(a.text for a in world.already)
    if world.fix and values["world.check"]:
        text += "\nThe last reply got this wrong. Tell it right from now on, without a word about the mistake: " + " / ".join(world.fix)
    return text


# --- details used too often ---

COMMON = set("""about above across after again against ahead almost along already also although always another anything around away
back because been before began begin behind being below beneath beside between beyond both came catch come comes could does doesn doing done down
each either else enough even ever every everything first five four from gave gets give gives goes going gone hand have having hear heard held here hers herself
himself hold holds inside into isn itself just keep keeps kept knew know known knows last leave leaves left less like little long look looked looking looks
made make makes many might mind moment more most move moves much must near need never next none nothing once only onto open opens other others over
part past perhaps place pulls puts quite rather reach reaches really right round said same says second seem seems seen sees sets several shall should side since slow slowly
some someone something somewhere soon stand standing stands still stop stops such sure take taken takes tell tells than that their them themselves then there these they
thing things think this those though three through time together told toward towards turn turned turning turns under until upon used very voice waiting waits
walk want wants wasn watch watches well went were what when where whether which while whole whom whose will with within without word words would years
your yours yourself""".split())
WINDOW, OFTEN = 8, 5


def overused(turns: list[dict], names: list[str], newest: str = "") -> list[str]:
    """Details in most of the last replies, unless they belong to the story or the player just named them."""
    told = [re.findall(r"[^\W\d_]+", t["text"].casefold().replace("’", "'")) for t in turns if t["kind"] == "narrator"]
    if len(told) < OFTEN + 1:
        return []
    skip = COMMON | {w for n in [*names, newest] for w in re.findall(r"[^\W\d_]+", n.casefold())}

    def details(words: list[str]) -> set[str]:
        fits = [len(w) > 3 and w not in skip for w in words]
        return {w for w, ok in zip(words, fits) if ok} | {f"{a} {b}" for a, b, x, y in zip(words, words[1:], fits, fits[1:]) if x and y}

    recent, before = [details(w) for w in told[-WINDOW:]], [details(w) for w in told[:-WINDOW]]
    count = Counter(d for reply in recent for d in reply)
    found = [d for d, n in count.most_common() if n >= OFTEN and not (len(before) >= WINDOW and sum(d in b for b in before) >= len(before) / 2)]
    pairs = [d for d in found if " " in d]
    return [*pairs, *(d for d in found if " " not in d and not any(d in p.split() for p in pairs))][:6]
