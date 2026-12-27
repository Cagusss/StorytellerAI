"""Who says what: finds the quoted words of a passage, so each can be shown in its speaker's colour."""
import re

from pydantic import BaseModel, Field

# "…", “…”, „…“ or „…”, »…«, «…». frontend/src/speech.tsx uses the same pattern; the numbers must agree.
QUOTE = re.compile(r'“[^“”]+”|„[^„“”]+[“”]|»[^»«]+«|«[^«»]+»|"[^"\n]+"')


class Speaker(BaseModel):
    quote: int = Field(description="The number of the quote")
    who: str = Field("", description="Recorded name of the one who says it; empty when it isn't clear or isn't speech")


# "I ask Nyra if she knows him": a question, though it was typed as a deed. Whatever follows another "and" may be a deed of its own.
_ASKED = re.compile(r"""\W*(?:(?:then|and|so|now|next),?\s+)?i\s+(?:\w+ly\s+|then\s+)?ask\s+(?:(?!\b(?:and|then|while|before|after)\b)[^.!?;:]){0,60}?\b(?:if|whether|what|who|whom|whose|why|where|when|which|how)\b
    (?:(?!\b(?:then|while)\b|\band\s+(?!(?:if|whether|what|who|whom|whose|why|where|when|which|how|the|an?|his|her|their|its|my|our)\b))[^.!?;])*[.?!]?\s*""", re.I | re.X)


def asks(kind: str, text: str) -> bool:
    """Is what the player typed a question to somebody, and nothing else beside it?"""
    return kind == "say" and "?" in text or kind == "do" and bool(_ASKED.fullmatch(text))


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
