"""What must still be right many scenes later: promises, debts, passwords, hiding places, who somebody really is.

A fact is part of the story's state, like a card, so undoing a turn takes it back and exports carry it along.
Here is what one looks like and what the helper may report. world.py checks and saves it, memory.py picks what the narrator gets."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field

Kind = Literal["promise", "debt", "secret_word", "relation", "hiding_place", "deal", "injury", "gift", "death", "rule", "private", "other"]
State = Literal["open", "settled", "replaced", "true"]
TO_SETTLE = ("promise", "debt", "deal")  # these are open until somebody keeps, pays or breaks them
A_REPLY = 2  # facts one reply may add

# A player who asks about a debt may not use any other word of it.
ASKED_AS = {
    "promise": "promise swear word", "debt": "debt owe", "secret_word": "password secret", "relation": "", "hiding_place": "hide", "deal": "deal",
    "injury": "hurt wound", "gift": "gift give", "death": "die kill", "rule": "rule allow forbid", "private": "message letter whisper", "other": "",
}


class Fact(BaseModel):
    kind: Kind = "other"
    text: Annotated[str, Field(max_length=600)]
    who: list[str] = []  # everyone it is about except the player's character, by the names on their cards
    where: str = ""
    at: int = 0  # minutes since the start of the story
    reason: str = ""
    other_words: list[str] = []  # only for finding it; the narrator never sees them
    known_by: list[str] = []  # who was there and awake when it came up, or was told since; "everyone" for what is public
    state: State = "true"
    ended: int | None = None  # when it was settled or replaced
    replaced_by: str = ""
    source: int = 0  # id of the entry it comes from
    quote: str = ""
    pinned: bool = False
    edited: bool = False  # the player changed it
    own: bool = False  # the player wrote it, so undo leaves it alone

    @property
    def live(self) -> bool:
        return self.state in ("open", "true")


class FactNew(BaseModel):
    kind: Kind = "other"
    fact: str = Field("", description="One sentence with names, never he or she, that makes sense alone and says what is true, at most 30 words")
    who: list[str] = Field([], description="Names of everyone it is about, except the player's character")
    where: str = Field("", description="The place it is about, if there is one, such as where something is hidden")
    reason: str = Field("", description="Why, if the passage says so, at most 12 words")
    other_words: list[str] = Field([], description="Three to six everyday words that aren't in the fact, with which somebody might ask about it later, such as owe, repay, settle")
    quote: str = Field("", description="At most twelve words, copied exactly from the passage, that show it")


class FactChange(BaseModel):
    number: int = Field(0, description="The number under Facts on record")
    how: Literal["settled", "replaced"] = Field("settled", description="settled: the promise is kept or broken, the debt paid, the deal done. replaced: it isn't true any more")
    instead: str = Field("", description="Only for replaced: one sentence with what is true now")
    quote: str = Field("", description="At most twelve words, copied exactly from the passage, that show it")


class Lasting(BaseModel):
    """Added to what the helper reports about a passage."""

    facts_new: list[FactNew] = Field([], description="Usually empty")
    facts_changed: list[FactChange] = Field([], description="Usually empty")


class FactTold(BaseModel):
    number: int = Field(0, description="The number under Facts on record")
    name: str = Field("", description="Who learned it in this passage and didn't know it before")
    quote: str = Field("", description="At most twelve words, copied exactly from the passage, that show it")


class Private(BaseModel):
    what: str = Field("", description="One sentence with names, never he or she: from whom it came and exactly what it says, such as Ada wrote to Ben on his phone that she is leaving the city. At most 30 words")
    known_to: list[str] = Field([], description="Names of everyone besides the player's character who knows it: who wrote or said it, and whoever read or heard it too. Not those who were only near")
    quote: str = Field("", description="At most twelve words, copied exactly from the passage, that show it")


class Unshared(BaseModel):
    """Added when the app keeps track of who knows what."""

    private: list[Private] = Field([], description="Usually empty")


class Learning(BaseModel):
    """The same, once there is something on record that somebody can learn."""

    facts_told: list[FactTold] = Field([], description="Usually empty")


class Collected(BaseModel):
    """The same for a whole part of an older story."""

    facts_new: list[FactNew] = []
    facts_changed: list[FactChange] = []


WHAT = """a promise, a debt, a deal, a password or a secret somebody told, who is related to whom or who somebody really is, where something is hidden, how a lasting injury came about, a gift, who killed whom, a rule somebody set. \
One full sentence with names that makes sense alone. Not moods, plans, opinions, talk, or what is only seen, feared or supposed. \
Never what somebody comes across on the way: buildings, ruins, carvings, stones, paths, smoke, sounds, weather, tracks, camps, things lying about, or strangers who pass"""
REPORT = f"""
- facts_new: usually empty, at most {A_REPLY}. Only what must still be right many scenes later: {WHAT}. Nothing that is under Facts on record already.
- facts_changed: a fact on record that this passage settles or makes untrue, by its number. Talking about it changes nothing."""

REPORT_TOLD = """
- facts_told: somebody other than the player's character learned a fact on record in this passage, because it was said to them, they overheard it or they saw it. One entry for each person and fact. \
Only what they really learned: whoever hears one part of a secret hasn't learned the other facts about it."""
REPORT_PRIVATE = f"""
- private: usually empty, at most {A_REPLY}. Something the player's character learned, sent or said that others who are there didn't notice: a message or a call on a phone, a letter, a whisper, a talk apart, a thought put in words, something only they saw. \
Write down the secret itself, with its names, places and things: not that a message came, but what it says. Only what the player's character has learned by now: nothing that stands only in the record, least of all a SECRET of it. If the text doesn't tell what it says, leave it out, and so with a look, a gesture or a silence. \
A wish that nobody is told is an entry of its own, because somebody can learn the secret without learning that it is one. \
What is said aloud in front of the others is not private. Being in the same room as a phone or a letter is not knowing what it says."""
# Only for the first reply: what stands in the opening was never a newest passage, so a secret in it would be on nobody's record.
BEGAN = "How the story began, before that. Everything in it is on record except what is private, so take only entries for private from it, with quotes from it. Whoever has been told since then, in the newest passage, belongs to known_to:\n"
EMPTY = re.compile(r"\b(?:unread|without (?:telling|saying|revealing|showing|explaining)|not (?:telling|saying|revealing|showing)|(?:did|could|does|can)(?: not|n['’]t) (?:make out|hear|say|tell|reveal|read|understand))\b", re.I)  # says that something was kept back, but not what
SAYS = re.compile(r"\b(?:that|says?|said|wrote|writes|told)\b", re.I)


def is_empty(what: str) -> bool:
    """Does it only say that something was kept back? "She wrote that she is leaving, but did not say when" does say something."""
    kept = EMPTY.search(what)
    return bool(kept and not SAYS.search(what[:kept.start()]))


EVERYONE = "everyone"

COLLECTOR = f"""You go through an older part of an interactive story and collect the lasting facts in it, so that the narrator gets them right much later.

- facts_new: at most six, the most important ones. Only what must still be right many scenes later: {WHAT}. Nothing that is under Facts on record already.
- facts_changed: a fact on record that this part settles or makes untrue, by its number.
- Better no fact than one the text doesn't say. Copy the words that show it into quote.
- Write in English."""


_HIDDEN = re.compile(r"\b(?:hid\w*|bury|buried|stash\w*|conceal\w*|secret\w*|lock\w*|tucked|sewn)\b", re.I)


def lasts(kind: str, text: str, names: list[str], cards: list[str]) -> bool:
    """Models also report the scenery: smoke, footprints, carved stones. It comes as "other" or as a hiding place in which nobody hid anything.
    Those two only stay when they begin with somebody: one of the `names`, or a person known by what they do ("The charcoal burner")."""
    if kind not in ("other", "hiding_place") or kind == "hiding_place" and _HIDDEN.search(text):
        return True
    start = " ".join(text.split()[:5]).replace("’", "'")
    called = [w for n in names for w in re.findall(r"[^\W_]+", n) if len(w) > 2 and w[0].isupper()]
    return any(re.search(rf"\b{re.escape(w)}\b(?!'s)", start) for w in called) or any(re.match(rf"The {re.escape(c)}\b(?!'s)", text, re.I) for c in cards)


def listed(facts: list[Fact]) -> str:
    return "\n".join(f"{i}. {f.text}" for i, f in enumerate(facts, 1)) or "none"


def sentence(text: str) -> str:
    text = " ".join(text.split())
    return text if not text or re.search(r"[.!?…\"”]$", text) else text + "."
