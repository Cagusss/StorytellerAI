"""Who says what: finds the quoted words of a passage, so each can be shown in its speaker's colour."""
import re
from typing import Literal

from pydantic import BaseModel, Field

# "…", “…”, „…“ or „…”, »…«, «…». frontend/src/speech.tsx uses the same pattern; the numbers must agree.
QUOTE = re.compile(r'“[^“”]+”|„[^„“”]+[“”]|»[^»«]+«|«[^«»]+»|"[^"\n]+"')


MOODS = ("happy", "angry", "sad", "surprised", "afraid", "disgusted", "calm", "melancholic")  # those the voice model knows


class Speaker(BaseModel):
    quote: int = Field(description="The number of the quote")
    who: str = Field("", description="Recorded name of the one who says it; empty when it isn't clear or isn't speech")


class Heard(Speaker):
    """For reading aloud with feeling."""

    mood: Literal["", "happy", "angry", "sad", "surprised", "afraid", "disgusted", "calm", "melancholic"] = Field("", description="How the voice sounds while saying it, judged from the passage; empty when it is an ordinary voice")


# "I ask Nyra if she knows him": a question, though it was typed as a deed. Whatever follows another "and" may be a deed of its own.
_ASKED = re.compile(r"""\W*(?:(?:then|and|so|now|next),?\s+)?i\s+(?:\w+ly\s+|then\s+)?ask\s+(?:(?!\b(?:and|then|while|before|after)\b)[^.!?;:]){0,60}?\b(?:if|whether|what|who|whom|whose|why|where|when|which|how)\b
    (?:(?!\b(?:then|while)\b|\band\s+(?!(?:if|whether|what|who|whom|whose|why|where|when|which|how|the|an?|his|her|their|its|my|our)\b))[^.!?;])*[.?!]?\s*""", re.I | re.X)


def asks(kind: str, text: str) -> bool:
    """Is what the player typed a question to somebody, and nothing else beside it?"""
    return kind == "say" and "?" in text or kind == "do" and (bool(_ASKED.fullmatch(text)) or only_talk(kind, text) and any("?" in q for q in quotes(text)))


# "What do you need?" I ask, keeping my voice flat: what is left beside the words only says how they are said.
_HOW = r"(?:my|a|the)?\s*(?:\w+\s+){0,2}(?:voice|tone|eyes?|gaze|face|expression|chin|arms|head|look|smile|brow|eyebrow|words|breath)\b(?:\s+(?:\w+ly|and|flat|steady|low|calm|even|quiet|cold|level|soft|down|up|high|crossed|still|on|at|to|into|him|her|them|his|hers|their|eyes|face|neutral|light|dry)\b)*"
_TAG = re.compile(rf"""\W*(?:(?:and|then|so)\s+)?(?:i\s+(?:\w+ly\s+)?(?:ask|say|tell|answer|reply|whisper|murmur|mutter|call|shout|demand|add|repeat|snap|begin|continue|go\s+on)\b
    (?:\s+(?:to\s+)?(?:him|her|them|it|the\s+\w+|[A-Z]\w+)(?:\s+[A-Z]\w+)?)?(?:\s+(?:back|again|quietly|softly|\w+ly))*)?
    (?:\s*,?\s*(?:and\s+)?(?:(?:while|with)\s+)?(?:keep(?:ing)?|hold(?:ing)?|raising|raise|lowering|lower|narrowing|narrow|tilting|tilt|crossing|cross|meeting|meet|with|in)?\s*{_HOW})*\W*""", re.I | re.X)


def only_talk(kind: str, text: str) -> bool:
    """Is everything the player typed said to somebody? How it is said doesn't make it a deed."""
    if kind == "say":
        return True
    return kind == "do" and bool(QUOTE.search(text)) and all(_TAG.fullmatch(rest) for rest in QUOTE.split(text))


def quotes(text: str) -> list[str]:
    return QUOTE.findall(text)


def numbered(text: str) -> str:
    """For the model: every quote with its number."""
    found = quotes(text)[:40]
    return "\n".join(f"{i}. {q[:90]}" for i, q in enumerate(found, 1))


def speakers(answers: list[Speaker], text: str, find) -> dict[str, str]:
    """{"1": card id}. `find` turns a name into an id. A quote given to two people belongs to nobody."""
    count, out, unclear = len(quotes(text)), {}, set()
    for a in answers:
        key = find(a.who) if a.who.strip() else None
        if not key or not 1 <= a.quote <= count:
            continue
        number = str(a.quote)
        if out.get(number, key) != key:
            unclear.add(number)
        out[number] = key
    return {k: v for k, v in out.items() if k not in unclear}


def moods(answers: list[Speaker], text: str) -> dict[str, str]:
    """{"1": "angry"}, only for quotes said with feeling."""
    count = len(quotes(text))
    return {str(a.quote): a.mood for a in answers if getattr(a, "mood", "") and 1 <= a.quote <= count}


def carry_over(old: str, new: str, said: dict[str, str]) -> dict[str, str]:
    """After an edit: quotes that are still there word for word keep their speaker."""
    known: dict[str, set[str]] = {}
    for i, q in enumerate(quotes(old), 1):
        known.setdefault(q, set()).add(said.get(str(i), ""))
    out = {}
    for i, q in enumerate(quotes(new), 1):
        who = known.get(q, set())
        if len(who) == 1 and (one := next(iter(who))):
            out[str(i)] = one
    return out


def called(name: str) -> str:
    """"Unnamed guard" as it is said in a sentence. A name the player hasn't learned never shows up here."""
    return f"the {name[8:]}" if name.lower().startswith("unnamed ") else name


def addressed(lines: list[dict], world) -> list[dict] | None:
    """What the player says, row by row, with the names of those spoken to. None when it all goes to everyone."""
    out = []
    for line in lines:
        text = " ".join(line["text"].split())
        person = world.characters.get(line["to"])
        if text:
            out.append({"to": line["to"], "name": called(person.name), "text": text} if person else {"to": "", "name": "", "text": text})
    return out if any(x["to"] for x in out) else None


def row(line: dict) -> str:
    return f"To {line['name']}: {line['text']}" if line["to"] else line["text"]


def lines_of(turn: dict) -> list[dict]:
    """The rows of a saved or a new turn of the player."""
    versions = turn.get("versions") or []
    return (((versions[turn["active_version"]]["meta"] or {}).get("lines")) if versions else turn.get("lines")) or []
