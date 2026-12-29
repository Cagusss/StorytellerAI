"""Did the player's character really stay where they were?

The record keeper reads a passage for many things at once and sometimes misses that the scene has moved on.
When the words look like a journey and the place would stay the same, the helper is asked this one thing."""
import asyncio
import logging
import re

from pydantic import BaseModel, ConfigDict, Field

from .llm import LLMError
from .rules import ask_for_everything
from .world import PlaceChange, World, WorldUpdate, plain, same_place, stays_put

log = logging.getLogger(__name__)
PATIENCE = 25  # seconds for the model to answer

_WAY = (r"go|goes|going|went|walk\w*|drive|drives|drove|driving|ride|rides|rode|riding|run|runs|ran|running|head\w*|travel\w*|return\w*|sail\w*|fly|flies|flew|flying|climb\w*|hurry|hurries|hurried|"
        r"come|comes|came|get|gets|got|step\w*|move|moves|moved|slip\w*|sneak\w*|cross\w*|follow\w*|teleport\w*|jump\w*|board\w*|take|takes|took|make|makes|made")
# What the player writes: "I go to work", "we drive home", "I leave the flat".
GOING = re.compile(rf"\b(?:{_WAY})\b[^.!?]{{0,40}}?\b(?:to|into|onto|toward|towards|home|out|outside|inside|in|back|there|upstairs|downstairs|aboard|through|over|up|down)\b"
                   r"|\b(?:leave|leaves|leaving|left|enter\w*|arriv\w*|reach\w*|visit\w*|set (?:off|out)|(?:head\w*|make|makes|made) for|off to|(?:next|following) (?:morning|day|evening|night)|later)\b"
                   r"|\b(?:i|we|you)(?:['’]m| am|['’]re| are) (?:\w+ )?(?:at|in|back)\b", re.I)
# What the story tells of them. Others arrive too, so it has to be about "you" (or "we"), or name the time in between.
ARRIVED = re.compile(r"\b(?:you|we)\b(?: \w+){0,3} (?:arriv\w*|reach\w*|enter\w*|leave|left|step (?:in|into|out|through|off|onto)|walk (?:in|into|out|through)|get (?:to|home|off|out)|pull (?:up|into)|are back|find yourself)\b"
                     r"|\bby the time you\b|\b(?:drops?|brings?|takes?|carries|leads?) you (?:\w+ ){0,2}(?:to|at|into|in|off|home|through|out)\b", re.I)

ASKED = """You read one passage of an interactive story and say only where the player's character is at its end.

- left: true when they are somewhere else at the end than the place named as where they were: another building, another room with its own purpose, outside instead of inside, another street, town or ship. \
false when they only moved about in the same place, only plan to go, only talk or think about another place, or are still on the way out of it.
- place: where they are at the end, as a short name such as Harbor office or Marta's kitchen. Take the name from the known places when it is one of them. A place the passage only calls work, home or the office gets a name that fits what is known.
- quote: at most twelve words, copied exactly from the player's words or the passage, that show they are there."""


SPOT = """You read how an interactive story begins and say in which spot the player's character is.

- left: true when the place on record is a whole city, region, world, large ship or the like, and the story happens in one spot of it, such as an alley, an inn, a room or a deck. \
false when the place on record is that spot itself, or the text doesn't show a smaller one.
- place: that spot, as a short name, such as Alley by the harbor wall. Take the name from the known places when it is one of them.
- inside: the place on record.
- quote: at most twelve words, copied exactly from the text, that show they are there."""


class Whereabouts(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)  # left out, "left" would count as no

    left: bool = Field(False, description="Are they somewhere else than the place named first?")
    quote: str = Field("", description="At most twelve words, copied exactly, that show where they are")
    place: str = Field("", description="Short name of the place at the end of the passage")
    inside: str = Field("", description="The larger known place it lies inside, if there is one. Otherwise empty")
    description: str = Field("", description="What kind of place it always is, at most 15 words")
    looks: str = Field("", description="What it looks like, for a picture, at most 20 words")


async def check(roles, story_id: str, world: World, update: WorldUpdate, player_text: str, passage: str, told: str = "", opening: str = "") -> str:
    """Puts a missed change of place into the update. "went" when it is certain that they went somewhere, "narrowed" when they only turn out
    to be in one spot of the recorded place, together with everyone who is there, else nothing. `opening`: how the story began, for its first reply."""
    said = f"{told}\n{player_text}".strip()
    if not world.location or not passage and not told:
        return ""
    journey = bool(GOING.search(said) or ARRIVED.search(passage))
    if not stays_put(world, update, f"{said}\n{passage}"):
        return "narrowed" if not journey and same_place(update.location.inside, world.location) else ""
    if not journey and not opening:
        return ""
    old = update.location
    named = old.name.strip() if old else ""
    known = list(dict.fromkeys([*(p.name for p in world.locations.values()), *([named] if named else [])]))[-40:]
    begun = f"How the story began:\n{opening[-2000:]}\n\n" if opening else ""
    try:
        answer = await asyncio.wait_for(roles.ask(
            story_id, ASKED if journey else SPOT, f"{'Where they were before' if journey else 'On record'}: {world.location}\nKnown places: {', '.join(known)}\n\n{begun}The player's words: {said[-1500:] or '(none)'}\n\nWhat followed:\n{passage[-3000:]}", Whereabouts, 300), PATIENCE)
    except (LLMError, TimeoutError) as exc:
        log.warning("Asking where the player is failed: %s", exc)
        return ""
    place, text = " ".join(answer.place.split())[:80].strip(" ."), plain(f"{opening}\n{said}\n{passage}")
    shown = any(len(p := plain(part)) >= 6 and p in text for part in re.split(r"\.\.\.|…", answer.quote))
    if not answer.left or not place or not shown or same_place(place, world.location):
        return ""
    how = "narrowed" if not journey or opening and same_place(answer.inside, world.location) else "went"
    if named and not same_place(named, world.location) and same_place(named, place):
        return how  # the record keeper had it right, and its other details stay
    # Under the old name it still told what the new place is like.
    now = old.model_dump(include={"terrain", "happening", "weather", "temperature", "light", "hazards", "things"}) if old else {}
    update.location = PlaceChange(**now, name=place, inside=world.location if how == "narrowed" else answer.inside, description=answer.description, looks=answer.looks)
    return how
