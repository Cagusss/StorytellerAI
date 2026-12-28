"""People in the story who ask the player for help by themselves.

The app says when someone may, and the helper model whether the moment is right. What is offered waits as a quest with
the status "available" until the player says yes or no, in the story or in the Quests panel.
"""
import asyncio
import logging
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .llm import LLMError
from .rules import ask_for_everything
from .matter import THREADS, behind, in_use
from .world import Person, World, find_person, find_quest

log = logging.getLogger(__name__)

PACE = {"seldom": 25, "sometimes": 12, "often": 6}  # replies without news of a quest
AGAIN = 3  # replies to wait when the narrator let the moment pass
ROOM = 260  # tokens the hint may take
PATIENCE = 25  # seconds for the model to answer
OPEN = ("available", "active")

HINT = """[For you only: one of the people here may now ask {player} for help or offer a task of their own accord: {who}. It has to grow out of what they want or are troubled by and out of what is happening now, and sound like them. Let them say what they want done, why it matters to them, and what they offer for it. {world}Don't let {player} answer; that is the player's choice. If it would break the moment after all, leave it out and don't mention it.]"""


def _meta(turn: dict) -> dict:
    versions = turn.get("versions") or []
    return (versions[turn["active_version"]]["meta"] or {}) if versions else {}


def _news(meta: dict) -> bool:
    return any(e[0][0] == "quests" for c in meta.get("changes") or [] if isinstance(c, dict) for e in c.get("edits") or [])


def due(turns: list[dict], pace: int) -> bool:
    """Has it been quiet for long enough?"""
    replies = [_meta(t) for t in turns if t["kind"] == "narrator"]
    quiet = next((i for i, m in enumerate(reversed(replies)) if _news(m)), len(replies))
    return quiet >= pace and not any(m.get("asked") for m in replies[-AGAIN:]) and not (replies and replies[-1].get("held"))


def askers(world: World) -> list[Person]:
    """Who here could ask: not an enemy, and nobody whose last request is still open. Those with goals first."""
    waiting = {q.giver for q in world.quests.values() if q.status in OPEN}
    people = [p for p in world.characters.values() if p.here and p.alive and p.relationship >= -10 and p.name not in waiting]
    return sorted(people, key=lambda p: (not p.goals, -p.relationship))[:3]


def may_ask(world: World, turns: list[dict], how_often: str) -> list[Person]:
    """Who could ask with this reply, going by the records alone."""
    if how_often not in PACE or world.fight_round or world.fight or world.dead or not due(turns, PACE[how_often]):
        return []
    status = [q.status for q in world.quests.values()]
    return [] if status.count("available") >= 3 or status.count("active") >= 6 or in_use(world) and status.count("active") + status.count("available") >= THREADS else askers(world)


MOMENT = """You decide whether this is a good moment in a story for someone to bring up a wish or a task of their own to the player's character. Read the end of the story and the player's newest words.

- now: what is going on. "danger" for a weapon drawn, a threat, an attack, a chase or fear. "grief" for tears, mourning, shock or someone badly hurt. "closeness" for a tender, romantic or intimate scene. "busy" when the people here are in the middle of something that wouldn't wait, such as an argument, a confession or an important talk about something else. "calm" only when it is none of these.
- who: only when now is calm: the one of the people listed who would most naturally ask the player for something now. Leave it empty when none of them would, such as a stranger who hides their face, someone who means the player harm, or someone who isn't really there. When in doubt, leave it empty."""


class Moment(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    now: Literal["danger", "grief", "closeness", "busy", "calm"] = "busy"
    who: str = Field("", description="Their name exactly as listed, or empty")


async def right_moment(roles, story: dict, world: World, people: list[Person]) -> str:
    """The name of the one who may ask now; empty when it doesn't fit, or when nobody could say."""
    about = "\n".join(f"- {p.name}{', ' + p.role[:80] if p.role else ''}. {p.personality[:200]}{' Wants: ' + p.goals[:200] if p.goals else ''}" for p in people)
    recent = "\n".join(t["text"] for t in story["turns"][-4:-1])[-1800:]
    newest = story["turns"][-1]["text"][-1200:] if story["turns"] else ""
    try:
        answer = await asyncio.wait_for(roles.ask(story["id"], MOMENT, f"People here:\n{about}\n\nStory so far:\n{recent}\n\nNewest:\n{newest}", Moment, 120), PATIENCE)
    except (LLMError, TimeoutError) as exc:
        log.warning("Judging the moment failed: %s", exc)
        return ""
    who = answer.who.strip().casefold()
    return next((p.name for p in people if who and who in (p.name.casefold(), p.name.casefold().split()[0])), "") if answer.now == "calm" else ""


def hint(world: World, who: str, player: str) -> str:
    """What the narrator is told with this reply."""
    return HINT.format(
        player=player, who=who,
        world=("If the notes name a quest that they give here, use that one. " if world._atlas else "") + (f"{behind(world.coming).strip()} " if world.coming and world.coming.giver == who and in_use(world) else ""),
    )


def answer(state: dict, quest_id: str, yes: bool) -> dict:
    """The state after the player's yes or no."""
    world = World(**state)
    quest = world.quests.get(quest_id)
    if quest and quest.status == "available":
        quest.status = "active" if yes else "declined"
    return world.model_dump()


ANSWERED = """You keep the quests of a role-playing game. For each request listed, read the story and say two things.

- wanted: in one sentence, what has to be done, such as "Find Tom's ring in the old mill". Only what the story says.
- answer: how the player's own newest words answer this very request. "yes" only when they plainly agree to do it, such as "I'll do it", "Deal" or setting out to do it. "no" only when they plainly refuse. "unclear" for everything else: silence, a question, comfort, staying or waiting, talk about something else, or thanks. What the storyteller or other people say is no answer from the player."""


class Asked(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    number: int = 1
    wanted: str = Field("", description="At most 25 words")
    answer: Literal["yes", "no", "unclear"] = "unclear"


class AskedList(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    requests: list[Asked] = []


async def check_answers(roles, story: dict, world: World, quests: list, player_text: str, passage: str) -> None:
    """Corrects what the record keeper reported: an unclear reply is no yes, and every quest says what is to be done."""
    look, answering = [], set()
    for q in quests:
        key = find_quest(world, q)
        known = world.quests.get(key or "")
        if known:
            q.name = known.name
        waiting = known.status == "available" if known else bool(find_person(world, q.giver))
        if waiting and q.status in ("active", "declined"):
            answering.add(len(look))
        elif q.status not in OPEN or q.objective or (known and known.objective):
            continue
        look.append((q, known))
    if not look:
        return
    by_number: dict[int, Asked] = {}
    if player_text or any(not q.objective for q, _ in look):
        before = next((t["text"] for t in reversed(story["turns"]) if t["kind"] in ("narrator", "opening")), "")[-1500:]
        listed = "\n".join(f"{i + 1}. {q.name}{f', asked by {g}' if (g := q.giver or (known.giver if known else '')) else ''}" for i, (q, known) in enumerate(look))
        try:
            answer = await asyncio.wait_for(roles.ask(
                story["id"], ANSWERED, f"Requests:\n{listed}\n\nBefore:\n{before}\n\nThe player's newest words: {player_text or '(none)'}\n\nWhat followed:\n{passage[-1800:]}", AskedList, 100 + 90 * len(look)), PATIENCE)
            by_number = {a.number: a for a in answer.requests}
        except (LLMError, TimeoutError) as exc:
            log.warning("Reading the answer to a request failed: %s", exc)
    for i, (q, known) in enumerate(look):
        found = by_number.get(i + 1)
        if found and not q.objective and not (known and known.objective):
            q.objective = " ".join(found.wanted.split())[:300]
        if i not in answering:
            continue
        if known:  # it goes on waiting unless the player really answered
            q.status = {"yes": "active", "no": "declined"}.get(found.answer if found and player_text else "", "available")
        elif not player_text or found and found.answer != "yes":
            q.status = "available"
