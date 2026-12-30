"""Three ways to go on, asked for with a button or prepared after each reply. Nothing here changes the story."""
from pydantic import BaseModel, Field

from . import calls, restrictions
from .facts import TO_SETTLE
from .matter import known, steps
from .memory import told
from .rules import SKILL_NAMES
from .speech import QUOTE
from .world import World, world_of

WRITER = """You help the player of a story who doesn't know what to do next. You get only what their character knows. Suggest exactly three clearly different things the character could do now: one careful, one bold, one unexpected.

- Each is one short sentence of at most 20 words, written as the player would type it, in English and in the first person, such as: I follow the wet footprints down to the cellar.
- Each rests on something the story has said plainly: a person who is here or was named, a thing that was shown, a step that is still to be done. Name it with the words of the story. Don't hint at anything hidden, and don't suppose that somebody has something, knows something or lies unless the story says so.
- If it is only speech, write just the spoken words in quotation marks.
- If the character can't know yet what is wanted of them or why, one of the three asks exactly that.
- What the story has just answered isn't asked again, and what is done isn't done again.
- Never say how it turns out.
- skill: {skills}

Answer with JSON only: {{"options": [{{"text": "…", "skill": ""}}, …]}}"""
STORY = 14000  # characters of the story


class Option(BaseModel):
    text: str = Field(min_length=2, max_length=400)
    skill: str = ""


class Options(BaseModel):
    options: list[Option] = Field(min_length=3, max_length=3)


def ask(story: dict, world: World, skills: list[str], before: list[str], rules: str = "") -> list[dict]:
    """The whole question. No plan, clue, secret or person the player hasn't met is in it, so none can slip out."""
    player, lines = story["player"], []
    lines.append(f"The character: {player['name']}. {player.get('description') or ''}".strip())
    if world.location and (place := world.locations.get(world.location)):
        lines.append(f"They are here: {place.name}")
    if here := [p.name for p in world.characters.values() if p.here and p.alive]:
        lines.append(f"With them: {', '.join(here)}")
    if items := [i.name for i in world.inventory.values()]:
        lines.append(f"They carry: {', '.join(items[:20])}")
    rows = []
    for q in world.quests.values():
        if q.status == "active":
            open_steps = [s for s in steps(q.objective) if s not in q.done]
            rows.append(f"- {q.name}. " + " ".join([f"Still to do: {'; '.join(open_steps)}." if open_steps else "", *known(q)]).strip())
    rows += [f"- {f.text}" for f in world.facts.values() if f.state == "open" and f.kind in TO_SETTLE][-3:]
    if rows:
        lines.append("What they are after. One of the three leads towards it:\n" + "\n".join(rows[:6]))
    if about := [s for m in world.situations for s in known(m)]:
        lines.append("What they were told: " + " ".join(about))
    if before:
        lines.append(f"Not these again: {' | '.join(before)}")
    text = "\n\n".join(t["text"] if t["kind"] in ("narrator", "opening", "story") else f"[{player['name']}: {t['text']}]" for t in told(story["turns"]))
    lines.append(f"The story so far, newest last:\n{text[-STORY:]}")
    listed = f"one of {', '.join(skills)}; empty when it would need no roll." if skills else "always empty."
    return [{"role": "system", "content": "\n\n".join(x for x in (WRITER.format(skills=listed), rules) if x)}, {"role": "user", "content": "\n\n".join(lines)}]


def checked(options: Options, skills: list[str]) -> dict:
    """As actions the player could send: words alone in quotes are said, everything else is done."""
    named, out = {s.casefold(): s for s in skills}, []
    for option in options.options:
        text = option.text.strip()
        said = QUOTE.fullmatch(text)
        out.append({"kind": "say" if said else "do", "text": text[1:-1].strip() if said else text, "skill": named.get(option.skill.strip().casefold(), "")})
    return {"options": out}


async def suggest(store, roles, story_id: str, before: list[str] = ()) -> dict:
    """The same question for the button and for what is prepared while the player reads."""
    story, values = store.get_story(story_id), roles.values(story_id)
    info, profile = await roles.pick("narrator", story_id)
    world = world_of(story)
    skills = list(SKILL_NAMES[world.rules_mode])
    messages = ask(story, world, skills, list(before)[-9:], f"{restrictions.content(values)}\n{restrictions.ADULTS_ONLY}")
    newest, keep = next((t for t in reversed(story["turns"]) if t["kind"] == "narrator"), None), values["interface.keep_prompts"]
    kept = None
    if newest and keep != "none":  # listed in the log with the reply it was asked after
        kept = calls.Calls(store, story_id, None if keep == "all" else int(keep))
        kept.belongs_to(newest["id"], newest["active_version"])
    token = calls.current.set(kept)
    try:
        return checked(await roles.suggest(info, profile, messages, Options, 400), skills)
    finally:
        calls.current.reset(token)
