"""Work on the story done while the player reads: following the plan, checking the newest reply, planning what comes next.

Every job is one small question to the helper model. The next action stops it at once, and the reply goes on with the plan there is.
"""
import asyncio
import logging
import random
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import chance, offers, options, restrictions
from .cards import brief, fact_sources, setting
from .game import tell
from .facts import TO_SETTLE
from . import matter
from .llm import LLMError
from .matter import for_planner, still_to_do
from .memory import words
from .plan import RIDDLES, THREADS, Force, ScenePlan, StoryPlan, Thread, went_after
from .rules import ask_for_everything
from .store import NotFound
from .world import Already, Situation, World, new_id, plain, world_of

log = logging.getLogger(__name__)

SCENE_LASTS = 8  # replies until a scene is planned anew
CHECKED = 7000  # characters of the story before a reply that it is checked against
STUCK = 6  # replies without any news until something has to happen
FORGOTTEN = 6  # replies without a word about it until a question nobody planned is dropped
CARRIED = 2  # scenes that pass on a clue the player never went after


class Shape(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)


# --- is the newest reply true to the record? ---

CHECKER = """You check the newest passage of an interactive story: you compare its statements with what was told and noted before it.

- claims: the three to six statements of the newest passage, or up to eight in a long one, that are most tied to earlier facts: who somebody is, who is dead, family, sex, names, who gave, did, said or promised what, wounds and which part of the body, places and directions, numbers. One statement for each claim: a sentence that also gives a reason makes two, because the reason can be wrong by itself.
- If there is a part "What the world says", compare at least one claim with it, above all on open quests and the people here.
- now: copy the words of the statement. before: search the earlier text for the same person or thing and copy the words that speak about it.
- verdict: agrees; changed since, when time or an event told in between explains the difference; new, when nothing before speaks about it; contradicts, only when both can't be true.
- Guesses, lies, jokes, comparisons and moods of people are never contradictions, nor is what the player wrote. Weather, light, looks, money and belongings don't count. What isn't noted is not false.
- right: only for contradicts, one short sentence saying what is true.
- done: at most three things that happened in the newest passage and can't happen a second time in the same way: something opened, broken, sealed, given, taken, read or shown, a place passed or left, a question answered, who did what to whom. One short sentence each, with names on both sides, and the words that show it. Not looks, moods or gestures."""


class Claim(Shape):
    now: str = Field("", description="Words of the newest passage, copied exactly, at most 20")
    about: str = Field("", description="The person or thing it is about")
    before: str = Field("", description="The words told or noted before about the same thing, copied exactly, at most 20; empty if there are none")
    verdict: Literal["agrees", "changed since", "new", "contradicts"] = "new"
    right: str = Field("", description="Only for contradicts: what is true, at most 25 words")


class Done(Shape):
    what: str = Field("", description="One sentence with names, at most 15 words")
    quote: str = Field("", description="Words of the newest passage that show it, copied exactly, at most 15")


class ReplyCheck(Shape):
    """Going through statement by statement, small models find far more than when asked for mistakes, and invent less."""

    claims: list[Claim] = []
    done: list[Done] = []


POSSESSIONS = re.compile(r"\b(money|carries)\b\s*:|^\W*\d+ coins\W*$", re.I)  # often not noted at all, so they prove nothing
UNKNOWN = re.compile(r"\b(nothing noted|not recorded|unknown)\b", re.I)


DONE_LASTS = 10  # replies
DONE_KEPT = 8


def remember_done(world: World, found: list[Done], passage: str, count: int, player: str, wrong: list[Claim] = ()) -> None:
    """The small things of a scene that no card holds, so that the same seal isn't broken twice."""
    kept = [a for a in world.already if 0 <= count - a.at < DONE_LASTS]
    for d in found[:3]:
        what = " ".join(d.what.split())[:160]
        about = words(what) - words(player)
        if len(about) < 2 or not stands(d.quote, passage) or not about & words(d.quote) or any(plain(d.quote) in plain(c.now) or plain(c.now) in plain(d.quote) for c in wrong if c.now.strip()):
            continue
        if any(len(about & words(a.text)) > 0.7 * len(about) for a in kept) or matter.gives_away(world, what, passage):
            continue
        kept.append(Already(text=what.rstrip(".") + ".", at=count))
    world.already = kept[-DONE_KEPT:]


def proven(found: ReplyCheck, record: str, passage: str) -> list[Claim]:
    """Only what can be shown word for word on both sides counts; models like to find something."""
    lines = record.splitlines()
    record, passage = f" {plain(record)} ", f" {plain(passage)} "

    def fair(c: Claim) -> bool:
        if UNKNOWN.search(c.before) or POSSESSIONS.search(c.before):
            return False
        if not re.match(r"\W*(race|age)\b", c.before, re.I):
            return True
        # "Race: Human." of one card says nothing about somebody else, so the passage has to name whose race it gets wrong.
        owner = next((line for line in lines if c.before.strip() in line), "").removeprefix("- ").split("(")[0].split(":")[0]
        return bool({*plain(owner).split()} & {*plain(c.now).split()})

    def there(words: str, text: str) -> bool:
        return len(plain(words)) > 3 and f" {plain(words)} " in text

    real = [c for c in found.claims if c.verdict == "contradicts" and c.right.strip() and there(c.before, record) and there(c.now, passage) and fair(c)]
    return real[:3]


def corrections(claims: list[Claim], open_record: str | None = None) -> list[str]:
    """`open_record`: what isn't from the world's own secrets. A mistake about those is put right without giving them away."""
    hidden = lambda c: open_record is not None and plain(c.before) not in plain(open_record)  # noqa: E731
    return [" ".join(c.right.split())[:240] + (" (The player may not know this: don't contradict it, but don't give it away either.)" if hidden(c) else "") for c in claims]


def take_back(world: World, before: World, wrong: list[Claim], entry: int) -> None:
    """Facts are saved before the check. One that rests on what was found wrong goes again, and what it replaced holds as before."""
    for key, fact in list(world.facts.items()):
        if fact.source != entry or fact.own or fact.edited or fact.pinned:
            continue
        quote = plain(fact.quote)
        if quote and any(quote in (now := plain(c.now)) or now in quote or len((q := words(quote)) & words(now)) > max(1, len(q) / 2) for c in wrong):
            del world.facts[key]
            for old, other in world.facts.items():
                if other.replaced_by == key and old in before.facts:
                    world.facts[old] = before.facts[old]


# --- how the plan goes on ---

FOLLOWER = """You keep the plan behind an interactive story up to date. Read the newest passage and say what of the plan has come true. Go only by what the passage says.

Every quote is at most fifteen words, copied exactly from the newest passage. What you can't show with a quote didn't happen.
- answered: the open questions to which the player now knows the answer, because the passage says it outright, each with that answer. A hint, a new detail, somebody mentioning the matter or saying that they don't know leaves the question open. Usually empty.
- happened: the next steps that have now happened. That somebody speaks of one or wants it is not enough.
- beats_told: the things that might happen in this scene and now did.
- clue_told: the words of the passage that tell the player the clue itself, not only that there is something to find out. Otherwise empty.
- ended: the endings of the scene that have come true. One is enough.
- scene_over: true when the scene is finished, because one of its endings was reached or the player has moved on from what it was about.
- question_answered: true only when the question of the whole story is settled for good.
- new_questions: at most one thing the passage showed as strange on purpose and left open, with the simple answer that fits the truth of the plan. Without such an answer leave it out. Not moods, not weather, no noise or light in the distance, nothing that is listed already or belongs to a question listed already. Usually empty."""


class Shown(Shape):
    number: int = 0
    quote: str = Field("", description="Words of the newest passage that show it, copied exactly")


class Answered(Shape):
    number: int = 0
    answer: str = Field("", description="The answer the player got, at most 25 words")
    quote: str = Field("", description="Words of the newest passage that say it, copied exactly")


class Riddle(Shape):
    question: str = Field("", description="At most 20 words")
    answer: str = Field("", description="What it really is, at most 20 words")


class Follow(Shape):
    answered: list[Answered] = []
    happened: list[Shown] = []
    beats_told: list[Shown] = []
    clue_told: str = Field("", description="Words of the newest passage that tell the clue, copied exactly, or empty")
    ended: list[Shown] = []
    scene_over: bool = False
    question_answered: bool = False
    new_questions: list[Riddle] = []


UNSURE = re.compile(r"\b(?:(?:do|does|did|can|could|would|will)(?:n['’]t| not)|never|cannot|can['’]t|won['’]t) (?:\w+ ){0,2}?(?:know|knew|say|tell|remember|recall|understand|answer)|\bno idea\b|\b(?:nobody|no one) (?:can |could |will |would )?(?:know|knew|say|tell|remember)s?\b|\bnot sure\b|\bunknown\b|\bwho knows\b", re.I)


def stands(quote: str, passage: str) -> bool:
    """Is it in the passage word for word? One or two words prove nothing."""
    q = plain(quote)
    return len(q.split()) > 2 and f" {q} " in f" {plain(passage)} "


def _shown(rows: list, count: int, passage: str) -> list[int]:
    """Which of `count` numbered things the passage really shows, counted from 0."""
    return sorted({r.number - 1 for r in rows if 0 < r.number <= count and stands(r.quote, passage)})


def proves(quote: str, step: str, passage: str, actor: str = "") -> bool:
    """A quote can be real and still prove nothing: "She pulls back her hood" is no step of somebody else. It has to speak of the step itself,
    and of the one who takes it: by name, there or in the sentence before."""
    about = words(step) - words(actor)
    if len(words(quote) & about) < min(2, len(about)):
        return False
    if not (who := words(actor)):
        return True
    rows = [plain(s) for s in re.split(r"(?<=[.!?])\s+|\n+", passage)]
    at = next((i for i, s in enumerate(rows) if plain(quote) in s), None)
    near = " ".join(rows[max(0, at - 1): at + 1]) if at is not None else quote
    return bool(who & words(f"{near} {quote}"))


def _answers(found: Answered, thread: Thread, passage: str) -> bool:
    if not found.answer.strip() or not stands(found.quote, passage) or UNSURE.search(found.quote) or UNSURE.search(found.answer):
        return False
    planned = words(thread.answer) - words(thread.setup)  # what only the answer says
    return not planned or bool(planned & words(found.answer))


def follow(world: World, found: Follow, passage: str, count: int = 0, said: str = "", planned: bool = True) -> None:
    """`passage`: what was told. `said`: what the player wrote before it. `count`: how many replies the story has. `planned`: is the plan of the story in use?"""
    if (scene := world.scene) and not scene.over:
        told_now = [r for r in found.beats_told if 0 < r.number <= len(scene.beats) and proves(r.quote, scene.beats[r.number - 1], passage)]
        for i in reversed(_shown(told_now, len(scene.beats), passage)):
            scene.told.append(scene.beats.pop(i))
        if scene.clue and stands(found.clue_told, passage) and not UNSURE.search(found.clue_told) and words(found.clue_told) & (words(scene.clue) - words(scene.about) or words(scene.clue)):
            scene.found, scene.clue = scene.clue, ""
        ended = _shown(found.ended, len(scene.endings), passage)
        if (found.scene_over or ended or scene.told and not scene.beats or scene.found and len(scene.beats) < 2):
            scene.over = True
            # A danger that belonged to the scene is over with it; thin ice stays thin.
            if (place := world.place) and scene.place == world.location and words(place.hazards) & words(" ".join([scene.at_stake, *scene.beats, *scene.told, *scene.endings, *scene.people_want])):
                place.hazards = ""
    if not planned or not (plan := world.plan):
        return
    open_, coming = plan.open, [f for f in plan.forces if f.next]
    for a in found.answered:
        if 0 < a.number <= len(open_) and open_[a.number - 1].status == "open" and _answers(a, open_[a.number - 1], passage):
            open_[a.number - 1].status, open_[a.number - 1].answer = "answered", " ".join(a.answer.split())[:300]
    for i in _shown([r for r in found.happened if 0 < r.number <= len(coming) and proves(r.quote, coming[r.number - 1].next, passage, coming[r.number - 1].name)], len(coming), passage):
        coming[i].done += 1
    told = words(f"{passage} {said}")
    for t in plan.open:
        about = words(t.setup)
        if t.last is None or len(about & told) >= min(2, len(about)):
            t.last = count
        elif (t.passing or not t.answer) and count - t.last >= FORGOTTEN:
            t.status = "dropped"
    known = {plain(t.setup) for t in plan.threads}
    for q in found.new_questions[:1]:
        if q.question.strip() and q.answer.strip() and not UNSURE.search(q.answer) and plain(q.question) not in known and len(plan.open) < RIDDLES:
            plan.threads.append(Thread(setup=" ".join(q.question.split())[:200], answer=" ".join(q.answer.split())[:300], passing=True, last=count))
    # Old answers say what is settled, but needn't be kept for good.
    settled = [t for t in plan.threads if t.status != "open"]
    plan.threads = [t for t in plan.threads if t.status == "open" or t in settled[-6:]]


# --- the plan of the story ---

STORY_PLANNER = """You plan an interactive story behind the scenes. The player decides what their character does; you decide only what is true in the world and what others want.

- Read the setup, the cards and what has happened. Everything already told is fixed. Explain it, don't change it.
- question: what the story is about, as one question. truth: what is really going on, at most 80 words.
- What the world says is true, also its secrets. If it already explains what is going on, that is the truth: build on it and invent no other cause, plot or number.
- What is said to be settled stays exactly so. The plan begins where it ends: what others do about it. No other reason, number or name for anything it explains.
- A master, parent, employer or rival the world names is that very person. Never invent a second one.
- Choose one simple truth that ties together as many of the existing people and open questions as possible. Prefer an ordinary human reason over a secret conspiracy.
- forces: one or two people, groups or natural dangers that act by themselves. Use people who already exist before you invent new ones. next_steps: two to four, in order. Each follows from what that force wants, and the player could notice it, hinder it or help it.
- question and truth have to do with what the player's character has promised, wants or was asked to do, if there is such a thing.
- open_questions: riddles the story has shown and not explained, at most three. A mere circumstance, such as having no money, is none. Each with its true answer and what brings the answer out.
- ties: who has what to do with the truth, only people who matter.
- Don't plan an ending, and don't write what the player's character does or feels.
- Fit the tone. Keep everything short and concrete."""


class ForceIdea(Shape):
    name: str = ""
    wants: str = Field("", description="One concrete goal")
    because: str = Field("", description="The cause, tied to the truth")
    next_steps: list[str] = Field([], description="Two to four, at most 20 words each")


class QuestionIdea(Shape):
    setup: str = Field("", description="What the player has seen or been told")
    answer: str = Field("", description="What it really is")
    show_when: str = Field("", description="What brings the answer out")


class StoryIdea(Shape):
    question: str = ""
    truth: str = ""
    forces: list[ForceIdea] = []
    open_questions: list[QuestionIdea] = []
    ties: list[str] = []


def story_plan(idea: StoryIdea) -> StoryPlan | None:
    cut = lambda text, limit=300: " ".join(text.split())[:limit]  # noqa: E731
    forces = [Force(name=cut(f.name, 80), wants=cut(f.wants), because=cut(f.because), next_steps=[cut(s, 200) for s in f.next_steps if s.strip()][:4]) for f in idea.forces if f.name.strip()][:2]
    if not idea.truth.strip() or not forces:
        return None
    threads = [Thread(setup=cut(q.setup), answer=cut(q.answer), show_when=cut(q.show_when)) for q in idea.open_questions if q.setup.strip()][:THREADS]
    return StoryPlan(question=cut(idea.question), truth=cut(idea.truth, 700), forces=forces, threads=threads, ties=[cut(t) for t in idea.ties if t.strip()][:6])


# --- the plan of the scene ---

SCENE_PLANNER = """You plan the scene an interactive story is in now, from what is on record and the last passages. The player decides what their character does; you plan only the world and the other people.

- at_stake: what can be won, lost or learned here, in one sentence.
- people_want: for each person here, "Name: what they want right now".
- toward: the one goal or question listed under "What matters" that this scene moves closer to. Take one of those the player asked for or agreed to, if there are any; another one only if the scene before was about one of them already. Among several, choose the one the story has left alone longest.
- beats: one to three things that could happen next. The first one brings `toward` closer, also from far away: someone who knows about it, a trace, a message, or a place on the way. Each has a cause in the record or in what the player just did, and names it. At least one lets the player get closer to an answer or a goal.
- They are possibilities, not orders. Beats are about other people and the world. Never plan what the player's character does, says, takes or feels, and leave them out of people_want.
- clue: one fact the player can find out here, taken from the plan if there is one. about: the thing the player would look at or ask for, in their words. tell: exactly what they learn, in plain words. If it is a name, a number, a place or a message, write it out; never write that there is one. Never rest it on something about the player's character that isn't on record. Both empty if there is none.
- What is said to be settled stays exactly so. A beat or a clue brings one of its steps closer or shows a part of it as it stands there, and never explains it in another way.
- If a clue is given as fixed, copy it unchanged.
- ends_when: one to three things of which each alone finishes this scene.
- Don't bring in a new mystery or a stranger. Every name, thing and oddity in the beats and the clue is already on record or in the story. Work with who and what is there.
- If this is travel or rest with nothing at stake, say so and give one beat that leads to the next place that matters."""


class ClueIdea(Shape):
    about: str = Field("", description="What the player would look at or ask for, at most 8 words, or empty")
    tell: str = Field("", description="What they learn, written out, at most 25 words, or empty")


class SceneIdea(Shape):
    toward: str = Field("", description="The goal or question this scene moves closer to")
    at_stake: str = Field("", description="At most 25 words")
    people_want: list[str] = Field([], description="At most 20 words each")
    beats: list[str] = Field([], description="One to three, at most 30 words each")
    clue: ClueIdea = ClueIdea()
    ends_when: list[str] = Field([], description="One to three, at most 12 words each")

    @field_validator("clue", mode="before")
    @classmethod
    def _plain_clue(cls, v):
        return {"tell": v} if isinstance(v, str) else v or {}

    @field_validator("ends_when", mode="before")
    @classmethod
    def _one_ending(cls, v):
        return [v] if isinstance(v, str) else v or []


def led_by(name: str, text: str) -> bool:
    """Is the player's character the one who acts here? Then it is not for the plan. "Rowan's horse" and "If Rowan asks" are fine."""
    first = re.escape(name.split()[0]) if name.split() else ""
    return bool(first) and bool(re.match(rf"\W*(?:{re.escape(name)}|{first})\b(?!['’]s)", text, re.I))


def replies(story: dict) -> list[dict]:
    return [t for t in story["turns"] if t["kind"] == "narrator"]


def _news(turn: dict) -> bool:
    """Did this reply move a quest or a relationship?"""
    meta = (turn["versions"][turn["active_version"]]["meta"] or {}) if turn.get("versions") else {}
    return any(e[0][0] == "quests" or "relationship" in e[0] for c in meta.get("changes") or [] if isinstance(c, dict) for e in c.get("edits") or [] if e and e[0])


def stuck(story: dict) -> bool:
    last = replies(story)[-STUCK:]
    return len(last) == STUCK and not any(map(_news, last))


def goals_of(world: World) -> list[str]:
    """What the player wants, agreed to or was promised, in the order in which it counts."""
    agreed = [f.text for f in world.facts.values() if f.state == "open" and f.kind in TO_SETTLE]
    return [*(f"{q.name}. {still_to_do(q)}".strip() for q in list(world.quests.values()) if q.status == "active"), *agreed[-3:]][:6]


def scene_due(story: dict, world: World) -> bool:
    scene, count = world.scene, len(replies(story))
    if world.fight_round or world.dead:
        return False
    return not scene or scene.over or scene.place != world.location or count - scene.at >= SCENE_LASTS or count < scene.at


Job = Literal["check", "facts", "follow", "story", "event", "scene", "moment"]


class Ahead:
    """The jobs that follow a reply, one at a time. What isn't done when the player goes on is left out, except a missing plan."""

    def __init__(self, store, roles):
        self.store, self.roles = store, roles
        self.dice: random.Random = random.SystemRandom()
        self._after: dict[str, tuple[tuple, set[Job]]] = {}  # story id: the reply they follow, and the jobs still to do
        self._coming: dict[str, tuple[str, dict]] = {}
        self._asked: dict[str, tuple] = {}  # story id: the reply for which choices are to be prepared
        self._choosing: dict[str, asyncio.Event] = {}  # set once the question about them is over
        self._quiet: dict[str, tuple] = {}  # story id: the reply after which nobody has a reason to ask for help

    @staticmethod
    def _reply(story: dict) -> tuple | None:
        last = story["turns"][-1] if story["turns"] else None
        return (last["id"], last["active_version"]) if last and last["kind"] == "narrator" else None

    # --- choices for what to do next, for whoever wants them after every reply ---

    @staticmethod
    def _told(story: dict) -> tuple | None:
        """The newest entry, if it is told and not the player's own."""
        last = story["turns"][-1] if story["turns"] else None
        return (last["id"], last["active_version"]) if last and last["kind"] in ("narrator", "opening") and last["versions"] else None

    def _kept(self, story: dict) -> list | None:
        return (story["turns"][-1]["versions"][story["turns"][-1]["active_version"]]["meta"] or {}).get("ways") if self._told(story) else None

    def ask_ways(self, story_id: str) -> None:
        """Prepare them for the newest entry, unless they are there. The cards' task does it before anything else."""
        self._asked.pop(story_id, None)
        if self.roles.values(story_id)["writing.auto_options"]:
            story = self.store.get_story(story_id)
            if (reply := self._told(story)) and not self._kept(story) and not world_of(story).dead:
                self._asked[story_id] = reply

    def wants_ways(self, story_id: str) -> bool:
        return story_id in self._asked

    async def ways(self, story_id: str) -> None:
        if not (reply := self._asked.get(story_id)):
            return
        over = self._choosing[story_id] = asyncio.Event()
        try:
            story = self.store.get_story(story_id)
            if self._told(story) == reply and self.roles.values(story_id)["writing.auto_options"]:
                found = await options.suggest(self.store, self.roles, story_id)
                self.keep_ways(story, found["options"])
        except NotFound:
            pass
        except Exception as exc:  # the button asks anew
            log.warning("Preparing choices failed: %s", exc)
        finally:  # stopped by the player, it stays asked for: whoever undoes comes back to this reply
            over.set()
            self._choosing.pop(story_id, None)
        if self._asked.get(story_id) == reply:
            del self._asked[story_id]

    async def ways_first(self, story_id: str) -> list | None:
        """Right after a reply, while the narrator is still loaded, when the work after it needs another model."""
        self.ask_ways(story_id)
        if not self.wants_ways(story_id):
            return None
        await self.ways(story_id)
        return self._kept(self.store.get_story(story_id))

    def keep_ways(self, story: dict, found: list[dict], more: bool = False) -> None:
        """With the version they were made for, if it still says the same. `more`: beside those that were there."""
        if reply := self._told(story):
            if more:
                found = [*(self._kept(story) or []), *found]
            self.store.keep_ways(story["id"], *reply, story["turns"][-1]["text"], found)
            if self._asked.get(story["id"]) == reply:
                del self._asked[story["id"]]

    async def prepared(self, story_id: str) -> list | None:
        """Those that are there, or being made just now."""
        if not self.roles.values(story_id)["writing.auto_options"]:
            return None
        if over := self._choosing.get(story_id):
            await over.wait()
        return self._kept(self.store.get_story(story_id))

    def follow_up(self, story_id: str, recorded: bool) -> None:
        """A reply is finished. `recorded`: it was told to its end, and what changed is on record."""
        self._after.pop(story_id, None)
        if recorded and (reply := self._reply(self.store.get_story(story_id))):
            self._after[story_id] = (reply, {"check", "facts", "follow", "story", "event", "scene", "moment"})

    def wanted(self, story: dict) -> bool:
        reply, jobs = self._after.get(story["id"], (None, None))
        return bool(jobs) and reply == self._reply(story)

    def no_moment(self, story_id: str, turns: list[dict]) -> bool:
        """Was it already found, while the player read, that nobody would ask for help now?"""
        last = next((t for t in reversed(turns) if t["kind"] == "narrator"), None)
        return bool(last) and self._quiet.get(story_id) == (last["id"], last["active_version"])

    async def catch_up(self, story_id: str) -> None:
        for job in ("check", "facts", "follow", "story", "event", "scene", "moment"):
            story = self.store.get_story(story_id)
            if not self.wanted(story):
                return
            reply, jobs = self._after[story_id]
            if job not in jobs:
                continue
            try:
                change = await getattr(self, f"_{job}")(story, world_of(story), self.roles.values(story_id))
            except Exception as exc:  # a job that fails is left out; the story goes on without it
                log.warning("Working ahead (%s) failed: %s", job, exc)
                change = None
            jobs.discard(job)
            if not change:
                continue
            story = self.store.get_story(story_id)
            if self._reply(story) != reply:  # taken back or told anew meanwhile
                return
            world = world_of(story)
            change(world)
            self.store.save_state(story_id, world.model_dump())

    async def _check(self, story: dict, world: World, values):
        if not values["world.check"]:
            return None
        *_, last = story["turns"]
        action = story["turns"][-2] if len(story["turns"]) > 1 and story["turns"][-2]["kind"] in ("do", "say", "story") else None
        before = world_of({**story, "state": self.store.state_before(story["id"], last["seq"])})
        name = story["player"]["name"]
        about = " ".join(x for x in (before.player.looks, story["player"]["description"]) if x)[:500]  # what they are, so that nobody else is taken for them
        record = brief(before, name, action["text"] if action else "", last["text"], values["world.card_budget"], lore=600).text
        roll = (last["versions"][last["active_version"]]["meta"] or {}).get("roll")
        told = _recent({**story, "turns": story["turns"][:-2 if action else -1]}, CHECKED)
        truths = before._atlas.truths(before) if before._atlas else ""
        # Numbers are what the helper overlooks, so they are compared here.
        counts = matter.miscounted(before, last["text"], f"{told}\n{action['text'] if action else ''}")
        try:
            found = await self.roles.ask(
                story["id"], CHECKER,
                f"The player's character is {name}. {about}\n\nThe record before the passage:\n{record}\n\n" + (f"What the world says, which is true, though the player may not know it:\n{truths}\n\n" if truths else "") + (f"Told before the passage:\n{told}\n\n" if told else "")
                + (f"What the player wrote, which is true: {action['text']}\n\n" if action else "") + (f"{tell(roll, name)}\n\n" if roll else "")
                + f"The newest passage:\n{last['text']}", ReplyCheck, 900)
        except LLMError:
            if not counts:
                raise
            found = ReplyCheck()
        wrong = proven(found, f"{record}\n{told}\n{truths}", last["text"])

        def change(w: World) -> None:
            w.fix = [*counts, *corrections(wrong, f"{record}\n{told}")][:4]
            take_back(w, before, wrong, last["id"])
            remember_done(w, found.done, last["text"], len(replies(story)), name, wrong)
        return change if wrong or counts or found.done else None

    async def _facts(self, story: dict, world: World, values):
        """Did the player ask for a reason the facts don't give, or the narrator bring up something new? Is the story still about them?"""
        rows = matter.settled(world)[:4]
        *_, action, last = [None, *story["turns"]]
        said = action["text"] if action and action["kind"] in ("do", "say", "story") else ""
        if not rows or world.dead or world.fight_round or not said:
            return None
        listed = "\n".join(f"{i + 1}. {m.name or 'The situation'}: {matter.as_read(m.matter, m.truth)}" for i, m in enumerate(rows))
        found = await self.roles.ask(story["id"], matter.KEEPER, f"The facts:\n{listed}\n\nThe player's newest words: {said}\n\nThe reply:\n{last['text']}", matter.Kept, 280)

        def change(w: World) -> None:
            if "?" in said and not w.fix:  # a reply that got something wrong gives no reasons to keep
                matter.add_reason(w, found, matter.settled(w)[:4])
            if found.left_behind and len(words(last["text"]) & words(listed) - words(story["player"]["name"])) < 8:
                w.left_behind = True
            elif not w.fix:
                matter.note_new(w, found, last["text"])
        return change

    async def _follow(self, story: dict, world: World, values):
        plan = world.plan if values["world.plan"] == "full" else None
        if values["world.plan"] == "off" or not (plan or world.scene and not world.scene.over):
            return None
        parts, scene = [], world.scene if world.scene and not world.scene.over else None
        numbered = lambda rows: "\n".join(f"{i + 1}. {r}" for i, r in enumerate(rows)) or "none"  # noqa: E731
        if plan:
            parts += [f"The question of the story: {plan.question}", f"The truth, which the player doesn't know: {plan.truth}", f"Open questions:\n{numbered(t.setup for t in plan.open)}",
                      f"Next steps:\n{numbered(f'{f.name}: {f.next}' for f in plan.forces if f.next)}"]
        if scene:
            parts += [f"The scene: {scene.at_stake}", f"What might happen in it:\n{numbered(scene.beats)}", f"The clue: {scene.clue or 'none'}", f"The scene ends with any one of these:\n{numbered(scene.endings)}"]
        *_, action, last = [None, *story["turns"]]
        said = action["text"] if action and action["kind"] in ("do", "say", "story") else ""
        passage = f"{said}\n\n{last['text']}" if said and action["kind"] == "story" else last["text"]
        before = f"What the player wrote before it, which shows only what they tried: {said}\n\n" if said and action["kind"] != "story" else ""
        if unlucky := _bad_luck({**story, "turns": [last]}):
            parts.append(unlucky.strip())
        found = await self.roles.ask(story["id"], FOLLOWER, "\n\n".join([*parts, f"{before}The newest passage:\n{passage}"]), Follow, 600)

        def change(w: World) -> None:
            names = [story["player"]["name"], *(p.name for p in w.characters.values())]
            found.new_questions = [q for q in found.new_questions if not chance.rests_on(q.question, chance.failures(story["turns"]), names)]
            follow(w, found, passage, len(replies(story)), said, bool(plan))
            if plan and found.question_answered:
                w.plan = None  # the next one begins where this one ended
        return change

    async def _story(self, story: dict, world: World, values):
        if values["world.plan"] != "full" or world.dead or world.plan and (world.plan.grounded or not world._atlas):
            return None
        truths = world._atlas.truths(world) if world._atlas else ""
        people = "\n".join(f"- {p.name}: " + "; ".join(x for x in (p.role, p.goals and f"wants {p.goals}", p.secrets and f"secret: {p.secrets}", p.about, "" if p.alive else "dead", " / ".join(p.meetings[-3:])) if x)[:500]
                           for p in list(world.characters.values())[-14:])
        quests = "; ".join(f"{q.name} ({q.status}): {q.objective}" for q in world.quests.values())
        earlier = "\n".join(m["text"] for m in list(self.store.memories(story["id"]).values())[-12:])[-5000:]
        idea = await self.roles.ask(
            story["id"], STORY_PLANNER,
            _setup(story, values) + (f"\n\nWhat the world says, which is true:\n{truths}" if truths else "") + f"\n\nHow it began:\n{story['opening'][:2500]}\n\nPeople on record:\n{people or 'none'}\n\nPlaces: {', '.join(p.name for p in world.locations.values()) or 'none'}\nQuests: {quests or 'none'}\n\n"
            + (f"{settled}\n\n" if (settled := for_planner(world)) else "") + _bad_luck(story)
            + (f"Earlier parts in short:\n{earlier}\n\n" if earlier else "") + f"The newest part:\n{_recent(story, 9000)}", StoryIdea, 1400)
        if not (plan := story_plan(idea)):
            return None
        plan.grounded = True
        names, unlucky = [story["player"]["name"], *(p.name for p in world.characters.values())], chance.failures(story["turns"])
        plan.threads = [t for t in plan.threads if not chance.rests_on(t.setup, unlucky, names)]

        def change(w: World) -> None:
            if w.plan:  # it was made without the world's facts, and so was the scene
                w.scene = None
            w.plan = plan
        return change

    async def _event(self, story: dict, world: World, values):
        """Rolls whether something happens by chance, and finds out what. The roll is saved first: an answer that comes too late is asked for again after the next reply."""
        level, event = values["world.random_events"], world.random_event
        if not level:
            return (lambda w: setattr(w, "random_event", None)) if event else None
        if world.fight_round or world.fight or world.dead:
            return None
        if event and event.what:
            return None if event.ready or event.size == "small" or not matter.in_use(world) else await self._behind_event(story, world, event)
        if not event:
            if not (event := chance.roll(level, story["turns"], self.dice)):
                return None
            world.random_event = event
            self.store.save_state(story["id"], world.model_dump())
        if event.size != "small" and matter.in_use(world) and matter.threads(world, len(replies(story))) >= matter.THREADS:
            return None  # it waits until one of the open matters is settled
        mood = await self.roles.ask(story["id"], chance.MOOD, _recent(story, 2500), chance.Mood, 60)
        if mood.now in ("danger", "grief", "closeness"):
            return lambda w: setattr(w, "random_event", chance.put_off(event))
        name, options = story["player"]["name"], chance.candidates(world, event.size, story["turns"], self.dice)
        about = (_setup(story, values) + f"\nDanger in this story: {values['rules.difficulty']}. {restrictions.violence_of_events(values)}"
                 + f"\n\nOn record:\n{brief(world, name, '', _newest(story), values['world.card_budget'], lore=600).text}")
        answer = await self.roles.ask(story["id"], chance.CHOOSER, chance.question(event.size, options, about, _recent(story, 5000)), chance.Happening, 350)
        found = chance.settle(event, answer, options, lambda text: led_by(name, text))
        if found and found.size != "small" and matter.in_use(world):  # saved first, because the facts take longer
            world.random_event = found
            self.store.save_state(story["id"], world.model_dump())
            return await self._behind_event(story, world, found)
        return lambda w: setattr(w, "random_event", found)

    async def _behind_event(self, story: dict, world: World, event):
        at = self._facts_for(story["id"], f"event {event.id} {event.what}")
        await matter.work_out(self.roles, story["id"], matter.writer(matter.SITUATION_WRITER, self.roles.values(story["id"])), matter.SituationFacts, fact_sources(story, world, None, "event"),
                              f"Settle the facts behind this event, which is about to happen and hasn't been told yet: {event.what} Its cause: {event.why or 'not said'} Keep both as they are. Under now, say how things stand just before it.", at)
        return lambda w: setattr(w, "random_event", w.random_event.model_copy(update={"matter": at["text"][0], "truth": at["text"][1], "ready": True})) if w.random_event and w.random_event.what == event.what else None

    def _facts_for(self, story_id: str, what: str) -> dict:
        """How far the facts of what comes next have been worked out. Only the newest of a story is kept."""
        if self._coming.get(story_id, ("",))[0] != what:
            self._coming[story_id] = (what, matter.fresh())
        return self._coming[story_id][1]

    async def _scene(self, story: dict, world: World, values):
        if values["world.plan"] == "off" or not scene_due(story, world):
            return None
        name, plan, parts = story["player"]["name"], world.plan if values["world.plan"] == "full" else None, []
        own = [f"Goal of the player: {g}" for g in goals_of(world)]
        planned = ([f"Question of the whole story: {plan.question}"] if plan and plan.question else []) + [f"Open question: {t.setup}" for t in (plan.open if plan else []) if t.answer and not t.passing]
        passing = [f"Open question: {t.setup}" for t in (plan.open if plan else []) if t.passing or not t.answer]
        groups = [("What the player asked for or agreed to", own), ("Questions of the plan", planned), ("Mentioned only by the way", passing)]
        if any(rows for _, rows in groups):
            parts.append("What matters, the most important first:\n" + "\n".join(f"{title}:\n" + "\n".join(f"- {m}" for m in rows) for title, rows in groups if rows))
        if settled := for_planner(world):
            parts.append(settled)
        if unlucky := _bad_luck(story):
            parts.append(unlucky.strip())
        if world.scene and world.scene.toward:
            parts.append(f"The scene before was about: {world.scene.toward}")
        if own and not (world.scene and any(words(world.scene.toward) & words(g) for g in own)):
            parts.append("This time `toward` is one of those the player asked for or agreed to.")
        if plan:
            parts.append(f"The plan of the story, which the player doesn't know:\nTruth: {plan.truth}\n" + "\n".join(
                [f"{f.name} wants {f.wants}. Next: {f.next or 'nothing more'}" for f in plan.forces] + [f"Open: {t.setup} {f'Answer: {t.answer}' if t.answer else 'It has no answer yet; let the clue or a beat give one.'}" for t in plan.open]))
        if world.scene and world.scene.at_stake:
            parts.append(f"The scene planned before, {'which is over' if world.scene.over else 'to be carried on where it still fits'}: {world.scene.at_stake} {' / '.join(world.scene.beats)}" + (f" This has happened and doesn't happen again: {' / '.join(world.scene.told)}" if world.scene.told else ""))
        old = world.scene
        kept = old if old and old.clue and (old.carried < CARRIED or went_after(old, story["turns"], [name, *(p.name for p in world.characters.values())])) else None
        if kept:
            parts.append(f"Fixed clue, not found out yet. Plan a scene in which the player can learn it. about: {kept.about or 'as it says'}. tell: {kept.clue}")
        if stuck(story):
            parts.append("Nothing has moved for several replies. The first beat must be something that happens now and calls for a decision.")
        idea = await self.roles.ask(
            story["id"], SCENE_PLANNER,
            _setup(story, values) + f"\n\nOn record:\n{brief(world, name, '', _newest(story), values['world.card_budget'], lore=800).text}\n\n" + "\n\n".join([*parts, f"The last passages:\n{_recent(story, 5000)}"]), SceneIdea, 700)
        cut = lambda text: " ".join(text.split())[:240]  # noqa: E731
        beats = [cut(b) for b in idea.beats if b.strip() and not led_by(name, b)][:3]
        scene = ScenePlan(place=world.location, at_stake=cut(idea.at_stake), people_want=[cut(p) for p in idea.people_want if p.strip() and not led_by(name, p)][:5],
                          beats=beats, toward=cut(idea.toward), about=cut(idea.clue.about) if idea.clue.tell.strip() else "", clue=cut(idea.clue.tell),
                          ends=[cut(e) for e in idea.ends_when if e.strip()][:3], at=len(replies(story)), since=len(replies(story)))
        if chance.rests_on(f"{scene.about} {scene.clue}", chance.failures(story["turns"]), [name, *(p.name for p in world.characters.values())]):
            scene.about = scene.clue = ""  # nothing is behind a bad roll, so there is nothing to find out
        if kept:  # what was said to be there stays what it is, until the player has it
            scene.about, scene.clue, scene.since, scene.carried = kept.about, kept.clue, kept.since, kept.carried + 1
        return (lambda w: setattr(w, "scene", scene)) if beats else None

    async def _moment(self, story: dict, world: World, values):
        """A no spares the next reply the question. A yes is asked again then, because the player's words may change it."""
        people = offers.may_ask(world, story["turns"], values["world.offers"])
        due = world.coming if matter.in_use(world) and world.coming and len(replies(story)) - world.coming.at < matter.FADES else None  # an old one may no longer fit
        if due and (one := [p for p in people if p.name == due.giver]):
            people = one
        if not people:
            return None
        if not (who := await offers.right_moment(self.roles, story, world, people)):
            self._quiet[story["id"]] = self._reply(story)
            return None
        if not matter.in_use(world) or due and due.giver == who:
            return None
        new = Situation(id=new_id(), kind="request", giver=who, at=len(replies(story)))
        if card := world._atlas and world._atlas.offered_by(world, who):
            fields = world._atlas.fields(card)
            new.name, new.matter, new.truth = card["name"], fields["matter"], fields["truth"]
        if not new.matter:
            at = self._facts_for(story["id"], f"request {who}")
            person = next(p for p in people if p.name == who)
            about = fact_sources(story, world, None, "request") + (f"\n\nThe quest of theirs that the world knows: {world._atlas.text(card['id'], 900)}" if card else "")
            await matter.work_out(self.roles, story["id"], matter.writer(matter.QUEST_WRITER, values), matter.QuestFacts, about,
                                  f"{who} is about to ask the player's character for help or to offer them a task. It hasn't been told yet. {f'They want: {person.goals}. ' if person.goals else ''}Settle the facts of it. "
                                  "It grows out of what they want or are troubled by and out of what is happening now, and is something one person can do.", at)
            new.matter, new.truth = at["text"]
        return lambda w: setattr(w, "coming", new)


def _bad_luck(story: dict) -> str:
    text = chance.failures(story["turns"])
    return f"This only tells how a roll of the player failed. It was bad luck or poor skill. Nothing and nobody caused it, so ask no question about it and explain it with nothing: {text[:900]}\n\n" if text else ""


def _setup(story: dict, values) -> str:
    return (f"World: {setting(story)}\nTone: {story['tone'] or 'not given'}\nThe player's character: {story['player']['name']}. {story['player']['description'][:800]}"
            + restrictions.in_plans(values))


def _recent(story: dict, limit: int) -> str:
    name = story["player"]["name"]
    return "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{name}: {t['text']}]" for t in story["turns"][-12:])[-limit:]


def _newest(story: dict) -> str:
    return "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{story['player']['name']}: {t['text']}]" for t in story["turns"][-2:])
