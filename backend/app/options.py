"""Three ways to go on, asked for with a button. Nothing here changes the story."""
from pydantic import BaseModel, Field

from .speech import QUOTE

ASK = """[Not part of the story. Pause it here and suggest exactly three clearly different things the player could do next: one careful, one bold, one unexpected.

- Each is one short sentence of at most 20 words, written as the player would type it, in English and in the first person, such as: I follow the wet footprints down to the cellar.
- If it is only speech, write just the spoken words in quotation marks.
- What the story has just answered isn't asked again.{goal}
- They fit the scene, what the character can do and what the character knows. Never reveal a secret and never say how it turns out.
- skill: {skills}{others}
Answer with JSON only: {{"options": [{{"text": "…", "skill": ""}}, …]}}]"""


class Option(BaseModel):
    text: str = Field(min_length=2, max_length=400)
    skill: str = ""


class Options(BaseModel):
    options: list[Option] = Field(min_length=3, max_length=3)


def ask(skills: list[str], before: list[str], goals: list[str] = ()) -> str:
    return ASK.format(goal=f"\n- One of them leads towards what the player is after: {' / '.join(goals)}" if goals else "", skills=f"one of {', '.join(skills)}; empty when it would need no roll." if skills else "always empty.", others=f"\n- Not these again: {' | '.join(before)}" if before else "")


def checked(options: Options, skills: list[str]) -> dict:
    """As actions the player could send: words alone in quotes are said, everything else is done."""
    known, out = {s.casefold(): s for s in skills}, []
    for option in options.options:
        text = option.text.strip()
        said = QUOTE.fullmatch(text)
        out.append({"kind": "say" if said else "do", "text": text[1:-1].strip() if said else text, "skill": known.get(option.skill.strip().casefold(), "")})
    return {"options": out}
