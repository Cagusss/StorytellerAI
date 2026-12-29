"""Did something reach only the player's character?

The record keeper reads a passage for many things at once and often misses a letter or a whisper. When the words look like one
and it reported nothing private, the helper is asked this one thing."""
import asyncio
import logging
import re

from pydantic import ConfigDict

from .facts import A_REPLY, BEGAN, REPORT_PRIVATE, Lasting, Private, Unshared
from .llm import LLMError
from .rules import ask_for_everything
from .matter import NEGATIVE, Stumble, sentences
from .memory import words
from .world import World, apply_lasting, awake_here

log = logging.getLogger(__name__)
PATIENCE = 25  # seconds for the model to answer

# Words that reach one person: somebody writes or whispers, or something written says it. A phone on the table is not enough.
SIGNS = re.compile(r"\b(?:writes?|wrote|written|texts|texted|messages|messaged|whisper(?:s|ed|ing)?|murmurs? (?:in|into|to) (?:your|my)|in(?:to)? (?:your|my) (?:ear|head|mind)|only you (?:hear|see|can)|"
                   r"(?:letter|message|note|text|e-?mail|telegram|scroll|diary|journal|screen|inscription) (?:says|said|reads?|tells|told|warns|warned|asks|asked)|reads?: ?[\"“‘']?\w)", re.I)

ASKED = """You read a part of an interactive story and say only what reached the player's character alone, while others were there.
""" + REPORT_PRIVATE + """
- What somebody else thinks, hides or notices is not known to the player's character, and is not private in this sense.
- If nothing reached them alone, leave the list empty."""


class OnlyYou(Unshared):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)


async def check(roles, story_id: str, world: World, name: str, update, player_text: str, passage: str, began: str = "") -> list[Private]:
    """What the record keeper has missed, or nothing."""
    if getattr(update, "private", None):
        return []
    return await ask(roles, story_id, world, name, passage, f"The player's words: {player_text or '(none)'}\n\n", began, player_text)


async def ask(roles, story_id: str, world: World, name: str, passage: str, before: str = "", began: str = "", player_text: str = "") -> list[Private]:
    here = awake_here(world) or (["whoever the text names"] if not world.characters else [])  # an opening of the player's own, where nobody has a card yet
    if not here or not SIGNS.search(f"{began}\n{player_text}\n{passage}"):
        return []
    try:
        found = await asyncio.wait_for(roles.ask(
            story_id, ASKED, f"The player's character is {name}. With them: {', '.join(here)}.\n\n" + (f"{BEGAN}{began}\n\n" if began else "")
            + f"{before}Newest passage:\n{passage}", OnlyYou, 350), PATIENCE)
    except (LLMError, TimeoutError) as exc:
        log.warning("Asking what is private failed: %s", exc)
        return []
    return found.private[:A_REPLY]


# --- how a story begins ---
# Asked before the facts of the story are settled. Otherwise those make up that a letter was read aloud, and the first reply goes by that.

class Opening(Unshared, Lasting):
    pass


def keep(world: World, found: list[Private], opening: str, name: str) -> None:
    """Puts what reached only the player's character in the opening on record, checked like everything else."""
    apply_lasting(world, Opening(private=found), [], opening, name, 0, lambda *a, **k: None, [])


def secrets(world: World) -> list[tuple[str, list[str]]]:
    """(what it says, who is there and doesn't know it). Nobody by name as long as nobody has a card."""
    here = awake_here(world) or ([] if world.characters else [""])
    return [(f.text, [n for n in out if n]) for f in world.facts.values() if f.kind == "private" and f.live and (out := [n for n in here if n not in f.known_by])]


def _named(names: list[str]) -> str:
    return " and ".join(names) or "Whoever else is there"


def for_facts(world: World) -> str:
    """For whoever settles the facts."""
    rows = [f"- {text} {_named(out)} {'do' if len(out) > 1 else 'does'} not know this: they haven't read it, heard it or been told." for text, out in secrets(world)]
    return "Private, and it stays so in your text:\n" + "\n".join(rows) if rows else ""


ALOUD = re.compile(r"\b(?:aloud|out loud)\b", re.I)
KNOWS = re.compile(r"\b(?:knows?|knew|heard|hears|overheard|overhears|learned|learnt|learns|was told|were told|has read|have read)\b", re.I)

# "If Holt learns", "whether he has heard", "wants to know what the letter said": they don't know it.
NOT_YET = re.compile(r"\b(?:if|unless|until|before|whether|once|when|the moment|as soon as|could|might|would)\b|\bto (?:know|learn|hear) (?:what|who|why|how)\b[^.]*\b(?:said|says|wrote|writes|read|reads)\b", re.I)

def let_slip(world: World, told: str, text: str) -> list[Stumble]:
    """The sentences of `text` in which somebody knows a secret of the player's character, although nothing in the story (`told`) lets them."""
    found = []
    for s in sentences(text) if (hidden := secrets(world)) else []:
        everyone = _named(list(dict.fromkeys(n for _, out in hidden for n in out)))
        if ALOUD.search(s) and not ALOUD.search(told):
            found.append(Stumble(words=s, wrong=f"The story doesn't say that anything was read or said aloud. {everyone} didn't hear it."))
        elif KNOWS.search(s) and not NEGATIVE.search(s) and not NOT_YET.search(s) and any(len(words(s) & words(what) - words(" ".join(out))) >= 2 and any(re.search(rf"\b{re.escape(n)}\b[^,;]*?{KNOWS.pattern}", s, re.I) for n in out) for what, out in hidden):
            found.append(Stumble(words=s, wrong=f"It is private. {everyone} can't know it."))
    return found
