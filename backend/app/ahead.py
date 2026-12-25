"""Work on the story done while the player reads: following the plan, checking the newest reply, planning what comes next.

Every job is one small question to the helper model. The next action stops it at once, and the reply goes on with the plan there is.
"""
import logging
import random
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import chance, offers
from .cards import brief, setting
from .game import tell
from .plan import RIDDLES, THREADS, Force, ScenePlan, StoryPlan, Thread
from .rules import ask_for_everything
from .world import World, plain, world_of

log = logging.getLogger(__name__)

SCENE_LASTS = 8  # replies until a scene is planned anew
CHECKED = 7000  # characters of the story before a reply that it is checked against
STUCK = 6  # replies without any news until something has to happen


class Shape(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)


# --- is the newest reply true to the record? ---

CHECKER = """You check the newest passage of an interactive story: you compare its statements with what was told and noted before it.

- claims: the three to six statements of the newest passage that are most tied to earlier facts: who somebody is, who is dead, family, sex, names, who gave, did, said or promised what, wounds and which part of the body, places and directions, numbers.
- now: copy the words of the statement. before: search the earlier text for the same person or thing and copy the words that speak about it.
- verdict: agrees; changed since, when time or an event told in between explains the difference; new, when nothing before speaks about it; contradicts, only when both can't be true.
- Guesses, lies, jokes, comparisons and moods of people are never contradictions, nor is what the player wrote. Weather, light, looks, money and belongings don't count. What isn't noted is not false.
- right: only for contradicts, one short sentence saying what is true."""


class Claim(Shape):
    now: str = Field("", description="Words of the newest passage, copied exactly, at most 20")
    about: str = Field("", description="The person or thing it is about")
    before: str = Field("", description="The words told or noted before about the same thing, copied exactly, at most 20; empty if there are none")
    verdict: Literal["agrees", "changed since", "new", "contradicts"] = "new"
    right: str = Field("", description="Only for contradicts: what is true, at most 25 words")


class ReplyCheck(Shape):
    """Going through statement by statement, small models find far more than when asked for mistakes, and invent less."""

    claims: list[Claim] = []


POSSESSIONS = re.compile(r"\b(money|carries)\b\s*:|^\W*\d+ coins\W*$", re.I)  # often not noted at all, so they prove nothing
UNKNOWN = re.compile(r"\b(nothing noted|not recorded|unknown)\b", re.I)


def proven(found: ReplyCheck, record: str, passage: str) -> list[str]:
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
    return [" ".join(c.right.split())[:240] for c in real[:3]]


# --- how the plan goes on ---

FOLLOWER = """You keep the plan behind an interactive story up to date. Read the newest passage and say what of the plan has come true. Go only by what the passage says.

- answered: the numbers of the open questions to which the player now knows the answer, because the passage says it outright. A hint, a clue, a new detail or somebody mentioning the matter leaves the question open. Usually empty.
- happened: the numbers of the next steps that have now happened.
- scene_over: true when the scene is finished, because its end was reached or the player has moved on from what it was about.
- question_answered: true only when the question of the whole story is settled for good.
- new_questions: at most two things the passage showed as strange on purpose and left open. Not moods, not weather, nothing that is listed already, nothing that belongs to a question listed already. Usually empty."""


class Follow(Shape):
    answered: list[int] = []
    happened: list[int] = []
    scene_over: bool = False
    question_answered: bool = False
    new_questions: list[str] = Field([], description="Each at most 20 words")


def follow(world: World, found: Follow) -> None:
    if world.scene:
        world.scene.over = world.scene.over or found.scene_over
    if not (plan := world.plan):
        return
    open_, coming = plan.open, [f for f in plan.forces if f.next]
    for n in set(found.answered):
        if 0 < n <= len(open_):
            open_[n - 1].status = "answered"
    for n in set(found.happened):
        if 0 < n <= len(coming):
            coming[n - 1].done += 1
    known = {plain(t.setup) for t in plan.threads}
    for text in found.new_questions[:2]:
        if text.strip() and plain(text) not in known and len(plan.open) < RIDDLES:
            plan.threads.append(Thread(setup=" ".join(text.split())[:200]))
    # Old answers say what is settled, but needn't be kept for good.
    settled = [t for t in plan.threads if t.status != "open"]
    plan.threads = [t for t in plan.threads if t.status == "open" or t in settled[-6:]]


# --- the plan of the story ---

STORY_PLANNER = """You plan an interactive story behind the scenes. The player decides what their character does; you decide only what is true in the world and what others want.

- Read the setup, the cards and what has happened. Everything already told is fixed. Explain it, don't change it.
- question: what the story is about, as one question. truth: what is really going on, at most 80 words.
- What the world says is true, also its secrets. If it already explains what is going on, that is the truth: build on it and invent no other cause, plot or number.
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
- toward: the one goal or question listed under "What matters" that this scene moves closer to. Choose one the story has left alone for a while.
- beats: one to three things that could happen next. The first one brings `toward` closer, also from far away: someone who knows about it, a trace, a message, or a place on the way. Each has a cause in the record or in what the player just did, and names it. At least one lets the player get closer to an answer or a goal.
- They are possibilities, not orders. Beats are about other people and the world. Never plan what the player's character does, says, takes or feels, and leave them out of people_want.
- clue: one fact the player can find out here, taken from the plan if there is one. Empty if there is none.
- ends_when: what finishes this scene.
- Don't bring in a new mystery or a stranger. Work with who and what is there.
- If this is travel or rest with nothing at stake, say so and give one beat that leads to the next place that matters."""


class SceneIdea(Shape):
    toward: str = Field("", description="The goal or question this scene moves closer to")
    at_stake: str = Field("", description="At most 25 words")
    people_want: list[str] = Field([], description="At most 20 words each")
    beats: list[str] = Field([], description="One to three, at most 30 words each")
    clue: str = Field("", description="At most 25 words, or empty")
    ends_when: str = Field("", description="At most 20 words")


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


def scene_due(story: dict, world: World) -> bool:
    scene, count = world.scene, len(replies(story))
    if world.fight_round or world.dead:
        return False
    return not scene or scene.over or scene.place != world.location or count - scene.at >= SCENE_LASTS or count < scene.at


Job = Literal["check", "follow", "story", "event", "scene", "moment"]


class Ahead:
    """The jobs that follow a reply, one at a time. What isn't done when the player goes on is left out, except a missing plan."""

    def __init__(self, store, roles):
        self.store, self.roles = store, roles
        self.dice: random.Random = random.SystemRandom()
        self._after: dict[str, tuple[tuple, set[Job]]] = {}  # story id: the reply they follow, and the jobs still to do
        self._quiet: dict[str, tuple] = {}  # story id: the reply after which nobody has a reason to ask for help

    @staticmethod
    def _reply(story: dict) -> tuple | None:
        last = story["turns"][-1] if story["turns"] else None
        return (last["id"], last["active_version"]) if last and last["kind"] == "narrator" else None

    def follow_up(self, story_id: str, recorded: bool) -> None:
        """A reply is finished. `recorded`: it was told to its end, and what changed is on record."""
        self._after.pop(story_id, None)
        if recorded and (reply := self._reply(self.store.get_story(story_id))):
            self._after[story_id] = (reply, {"check", "follow", "story", "event", "scene", "moment"})

    def wanted(self, story: dict) -> bool:
        reply, jobs = self._after.get(story["id"], (None, None))
        return bool(jobs) and reply == self._reply(story)

    def no_moment(self, story_id: str, turns: list[dict]) -> bool:
        """Was it already found, while the player read, that nobody would ask for help now?"""
        last = next((t for t in reversed(turns) if t["kind"] == "narrator"), None)
        return bool(last) and self._quiet.get(story_id) == (last["id"], last["active_version"])

    async def catch_up(self, story_id: str) -> None:
        for job in ("check", "follow", "story", "event", "scene", "moment"):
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
        found = await self.roles.ask(
            story["id"], CHECKER,
            f"The player's character is {name}. {about}\n\nThe record before the passage:\n{record}\n\n" + (f"Told before the passage:\n{told}\n\n" if told else "")
            + (f"What the player wrote, which is true: {action['text']}\n\n" if action else "") + (f"{tell(roll, name)}\n\n" if roll else "")
            + f"The newest passage:\n{last['text']}", ReplyCheck, 900)
        wrong = proven(found, f"{record}\n{told}", last["text"])
        return (lambda w: setattr(w, "fix", wrong)) if wrong else None

    async def _follow(self, story: dict, world: World, values):
        plan = world.plan if values["world.plan"] == "full" else None
        if values["world.plan"] == "off" or not (plan or world.scene and not world.scene.over):
            return None
        parts = []
        if plan:
            numbered = lambda rows: "\n".join(f"{i + 1}. {r}" for i, r in enumerate(rows)) or "none"  # noqa: E731
            parts += [f"The question of the story: {plan.question}", f"Open questions:\n{numbered(t.setup for t in plan.open)}",
                      f"Next steps:\n{numbered(f'{f.name}: {f.next}' for f in plan.forces if f.next)}"]
        if world.scene:
            parts.append(f"The scene: {world.scene.at_stake} It ends when: {world.scene.ends_when}")
        found = await self.roles.ask(story["id"], FOLLOWER, "\n\n".join([*parts, f"The newest passage:\n{_newest(story)}"]), Follow, 300)

        def change(w: World) -> None:
            follow(w, found if plan else Follow(scene_over=found.scene_over))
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
            + (f"Earlier parts in short:\n{earlier}\n\n" if earlier else "") + f"The newest part:\n{_recent(story, 9000)}", StoryIdea, 1400)
        if not (plan := story_plan(idea)):
            return None
        plan.grounded = True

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
        if world.fight_round or world.fight or world.dead or event and event.what:
            return None
        if not event:
            if not (event := chance.roll(level, story["turns"], self.dice)):
                return None
            world.random_event = event
            self.store.save_state(story["id"], world.model_dump())
        mood = await self.roles.ask(story["id"], chance.MOOD, _recent(story, 2500), chance.Mood, 60)
        if mood.now in ("danger", "grief", "closeness"):
            return lambda w: setattr(w, "random_event", chance.put_off(event))
        name, options = story["player"]["name"], chance.candidates(world, event.size, story["turns"], self.dice)
        about = (_setup(story, values) + f"\nDanger in this story: {values['rules.difficulty']}. Violence: {values['writing.violence']}."
                 + f"\n\nOn record:\n{brief(world, name, '', _newest(story), values['world.card_budget'], lore=600).text}")
        answer = await self.roles.ask(story["id"], chance.CHOOSER, chance.question(event.size, options, about, _recent(story, 5000)), chance.Happening, 350)
        found = chance.settle(event, answer, options, lambda text: led_by(name, text))
        return lambda w: setattr(w, "random_event", found)

    async def _scene(self, story: dict, world: World, values):
        if values["world.plan"] == "off" or not scene_due(story, world):
            return None
        name, plan, parts = story["player"]["name"], world.plan if values["world.plan"] == "full" else None, []
        matters = [f"Goal of the player: {q.name}. {q.objective}" for q in world.quests.values() if q.status == "active"][:4]
        if plan:
            matters += [f"Question of the whole story: {plan.question}"] if plan.question else []
            matters += [f"Open question: {t.setup}" for t in plan.open]
        if matters:
            parts.append("What matters:\n" + "\n".join(f"- {m}" for m in matters))
        if plan:
            parts.append(f"The plan of the story, which the player doesn't know:\nTruth: {plan.truth}\n" + "\n".join(
                [f"{f.name} wants {f.wants}. Next: {f.next or 'nothing more'}" for f in plan.forces] + [f"Open: {t.setup} {f'Answer: {t.answer}' if t.answer else 'It has no answer yet; let the clue or a beat give one.'}" for t in plan.open]))
        if world.scene and world.scene.at_stake:
            parts.append(f"The scene planned before, {'which is over' if world.scene.over else 'to be carried on where it still fits'}: {world.scene.at_stake} {' / '.join(world.scene.beats)}")
        if stuck(story):
            parts.append("Nothing has moved for several replies. The first beat must be something that happens now and calls for a decision.")
        idea = await self.roles.ask(
            story["id"], SCENE_PLANNER,
            _setup(story, values) + f"\n\nOn record:\n{brief(world, name, '', _newest(story), values['world.card_budget'], lore=800).text}\n\n" + "\n\n".join([*parts, f"The last passages:\n{_recent(story, 5000)}"]), SceneIdea, 600)
        cut = lambda text: " ".join(text.split())[:240]  # noqa: E731
        beats = [cut(b) for b in idea.beats if b.strip() and not led_by(name, b)][:3]
        scene = ScenePlan(place=world.location, at_stake=cut(idea.at_stake), people_want=[cut(p) for p in idea.people_want if p.strip() and not led_by(name, p)][:5],
                          beats=beats, clue=cut(idea.clue), ends_when=cut(idea.ends_when), at=len(replies(story)))
        return (lambda w: setattr(w, "scene", scene)) if beats else None

    async def _moment(self, story: dict, world: World, values):
        """A no spares the next reply the question. A yes is asked again then, because the player's words may change it."""
        people = offers.may_ask(world, story["turns"], values["world.offers"])
        if people and not await offers.right_moment(self.roles, story, world, people):
            self._quiet[story["id"]] = self._reply(story)
        return None


def _setup(story: dict, values) -> str:
    avoid = values["writing.avoid"].strip()
    return (f"World: {setting(story)}\nTone: {story['tone'] or 'not given'}\nThe player's character: {story['player']['name']}. {story['player']['description'][:800]}"
            + (f"\nNever part of this story: {avoid}" if avoid else ""))


def _recent(story: dict, limit: int) -> str:
    name = story["player"]["name"]
    return "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{name}: {t['text']}]" for t in story["turns"][-12:])[-limit:]


def _newest(story: dict) -> str:
    return "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{story['player']['name']}: {t['text']}]" for t in story["turns"][-2:])
