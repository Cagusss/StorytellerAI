"""Openings for a story and main characters, written by the local model. Nothing is saved here: the player looks first."""
import json
import random
import re
from typing import Annotated

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field, create_model

from . import matter, restrictions
from .prompts import voice
from .roles import Roles
from .rules import SKILL_NAMES, Mode, ask_for_everything
from .store import Invalid, Store
from .systems import DRAFTS

LISTED = 40  # cards of one kind a model gets to choose from
PERSON = ("name", "description", "age", "pronouns", "looks", "usual_clothes", "personality", "goals", "secrets")

OPENER = """You write openings for an interactive story: the first text the player reads, before they do anything.

- Each opening is one scene of 60 to 120 words. {voice}
- Put the player's character in a concrete place, with something already going on that concerns them: a person who wants something, a danger, a discovery, a deadline. Say clearly what is happening.
- Stop where the player has to decide. Never say what the player's character thinks, says, feels or has decided.
- Make the openings clearly different from each other in place, mood and kind of trouble, and different from the ones that exist already.
- matter and truth: settle what is behind the opening, in short, literal sentences that a stranger understands at first reading. matter: what happened before, who is here, who wants what and why, why it concerns the player's character and why they are here, what can be done first, and what happens if nobody does anything. truth: what the player still has to find out, and who knows it. A quiet opening needs no secret; then leave truth empty. Decide everything and never write "or" or "perhaps". The opening itself fits both and gives nothing of truth away.
- Fit the world, and the character if one is given. Use only people and places from the lists, or nameless ones.
- Write in English."""

CASTER = """You make the main character of an interactive story, whom the player will play.

- Make a person, not a type: a concrete past, something they want, something they fear or hide, and a flaw that gets them into trouble. Nothing generic, no chosen ones.
- They fit the world and its people. If the player says what they want, follow it exactly.
- Keep everything the player has already written, and build on it.
""" + restrictions.MAIN_CHARACTER_RULE + """
- Leave out how the story will go. Write in English."""


class OpeningsBody(BaseModel):
    world_id: str = ""
    world: str = Field("", max_length=20000)  # what this story says about its world
    tone: str = ""
    character: str = Field("", max_length=4000)  # who the player plays
    idea: str = Field("", max_length=2000)
    count: Annotated[int, Field(ge=1, le=5)] = 3
    avoid: list[str] = []  # names of openings the player has seen already


class CharacterBody(BaseModel):
    world_id: str = ""
    world: str = Field("", max_length=20000)
    tone: str = ""
    idea: str = Field("", max_length=2000)
    rules_mode: Mode = "simple_d20"
    person: dict[str, str] = {}  # what the player wrote; it stays


class Hero(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    name: str = Field("", description="Their full name, fitting the world")
    age: int = Field(30, description="In years")
    pronouns: str = Field("", description="she, he or they")
    looks: str = Field("", description="Race or people, sex, build, skin, face and hair. Only the body, never clothes, 20 to 40 words")
    usual_clothes: str = Field("", description="What they normally wear, fitting the world, at most 25 words")
    description: str = Field("", description="Where they come from, what they do and what they are known for, 40 to 80 words")
    personality: str = Field("", description="At most 40 words, with a flaw")
    goals: str = Field("", description="What they want and why, at most 30 words")
    secrets: str = Field("", description="What nobody else knows, at most 30 words")


def chosen_from(options: list[str], description: str):
    """A field with a fixed list of answers. Models without JSON mode may still miss it, so it is checked afterwards."""
    return (str, Field("", description=description, json_schema_extra={"enum": options}))


def pick(cards: list[dict], idea: str, dice: random.Random) -> list[dict]:
    """The cards a model hears about: those the player names first, the rest by chance, so that no two tries are alike."""
    wanted = {w for w in re.findall(r"\w{4,}", idea.casefold())}
    mixed = dice.sample(cards, len(cards))
    return sorted(mixed, key=lambda c: not wanted & {*re.findall(r"\w{4,}", c["name"].casefold())})[:LISTED]


def listed(cards: list[dict]) -> str:
    return "\n".join(f"- {c['id']}: {c['name']}. {c['summary'][:140]}" for c in cards)


def tidy(text: str, limit: int = 1500) -> str:
    return "\n\n".join(" ".join(p.split()) for p in re.split(r"\n\s*\n", text) if p.strip())[:limit]


def add_makers(app: FastAPI, store: Store, roles: Roles, dice: random.Random) -> None:
    def about_world(world_id: str, world: str = "", tone: str = "") -> tuple[str, list[dict], list[dict]]:
        """(the world in words, its cards, its openings)."""
        head, cards, starts = "", [], []
        if world_id:
            atlas = store.atlas(world_id)
            cards, starts = list(atlas.cards.values()), atlas.starts
            head = f"The world: {atlas.heading()}\n"
            if setting := atlas.cards.get("lore.setting"):
                head += f"{setting.get('description', '')[:2500]}\n"
            tone = tone.strip() or atlas.head.get("tone", "")
        if world.strip():
            head += f"{'In this story' if world_id else 'The world'}: {world.strip()[:4000]}\n"
        return head + (f"Tone: {tone.strip()}\n" if tone.strip() else ""), cards, starts

    @app.post("/api/suggest/openings")
    async def openings(body: OpeningsBody):
        head, cards, starts = about_world(body.world_id, body.world, body.tone)
        if not (head.strip() or body.idea.strip() or body.character.strip()):
            raise Invalid("Describe the world, your character or an idea first, so your model has something to go on.")
        of = lambda type_: [c for c in cards if c["type"] == type_]  # noqa: E731
        places, people = pick(of("location"), body.idea, dice), pick(of("character"), body.idea, dice)
        fields = {
            "name": (str, Field("", description="A title of two to five words")),
            **({"location": chosen_from([c["id"] for c in places], "Id of the place where it begins")} if places else {}),
            **({"present": (list[str], Field([], description="Ids of the people from the list who are in the scene, at most three", json_schema_extra={"items": {"type": "string", "enum": [c["id"] for c in people]}}))} if people else {}),
            "time": (str, Field("", description="Clock time, such as 21:30")),
            "opening": (str, Field("", description="The text itself")),
            "matter": (str, Field("", description="Four to eight sentences")),
            "truth": (str, Field("", description="At most three sentences, or empty")),
            "player_hint": (str, Field("", description="What sort of character it fits, a few words")),
        }
        one = create_model("Opening", __config__=ConfigDict(json_schema_extra=ask_for_everything), **fields)
        shape = create_model("Openings", __config__=ConfigDict(json_schema_extra=ask_for_everything), openings=(list[one], []))
        seen = list(dict.fromkeys([*(s["name"] for s in starts), *body.avoid]))[-30:]
        parts = [
            head.strip(),
            f"Places:\n{listed(places)}" if places else "",
            f"People:\n{listed(people)}" if people else "",
            f"The player's character: {body.character.strip()}" if body.character.strip() else "The player's character isn't known yet, so leave open who they are.",
            f"Openings that exist already: {'; '.join(seen)}" if seen else "",
            f"What the player wants: {body.idea.strip()}" if body.idea.strip() else "",
            f"Write {body.count} {'opening' if body.count == 1 else 'openings'}.",
        ]
        who = body.character.split(".")[0].split(",")[0].strip()[:80] or "the main character"
        answer = await roles.ask(None, matter.writer(OPENER.format(voice=voice(roles.values(), who)), roles.values()), "\n\n".join(p for p in parts if p), shape, 200 + 650 * body.count)
        known, made = {name.casefold() for name in seen}, []
        for o in answer.openings:
            text, title = tidy(o.opening), " ".join(o.name.split())[:80] or f"Opening {len(made) + 1}"
            if len(text) < 40 or title.casefold() in known:
                continue
            known.add(title.casefold())
            start = {"name": title, "opening": text}
            if places:
                start["location"] = o.location if any(c["id"] == o.location for c in places) else places[0]["id"]
            if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", o.time.strip()):
                start["time"] = o.time.strip()
            if here := [i for i in dict.fromkeys(getattr(o, "present", [])) if any(c["id"] == i for c in people)][:3]:
                start["present"] = here
            if hint := " ".join(o.player_hint.split())[:200]:
                start["player_hint"] = hint
            about, truth = matter.divided(tidy(o.matter, matter.LONGEST), tidy(o.truth, matter.LONGEST))
            if about and not matter.undecided(about):  # otherwise they are worked out when the story begins
                start |= {"matter": about, **({"truth": truth} if truth else {})}
            made.append(start)
        return made[:body.count]

    @app.post("/api/suggest/character")
    async def character(body: CharacterBody):
        """A main character for the creator, where everything can still be changed."""
        head, cards, _ = about_world(body.world_id, body.world, body.tone)
        mine = {k: v.strip() for k, v in body.person.items() if k in PERSON and v.strip()}
        peoples = pick([c for c in cards if c["type"] in ("race", "culture", "faction", "location")], body.idea, dice)[:25]
        fields, lists = {}, {}
        if body.rules_mode in DRAFTS:
            data = DRAFTS[body.rules_mode].creator()
            for field, group, what in (("class_id", "classes", "Class or career"), ("species", "species", "Species: the closest one"), ("ancestry", "ancestries", "Ancestry: the closest one"), ("background", "backgrounds", "Background")):
                if field == "species" and body.rules_mode == "pf2e":
                    continue
                if ids := [k for k in data.get(group) or {} if k != "custom"]:
                    lists[field] = ids
                    fields[field] = chosen_from(ids, what)
        elif body.rules_mode == "none":
            fields["good_at"] = (str, Field("", description="Skills, knowledge, powers and strengths, separated by commas, at most 25 words"))
            fields["bad_at"] = (str, Field("", description="Weaknesses and things they never learned, separated by commas, at most 15 words"))
        else:
            names = SKILL_NAMES["simple_d20"]
            fields["best_skills"] = (list[str], Field([], description="The four skills they are best at, best first", json_schema_extra={"items": {"type": "string", "enum": [*names]}}))
        shape = create_model("MainCharacter", __base__=Hero, **fields)
        parts = [
            head.strip(),
            f"Peoples, groups and places of this world:\n{listed(peoples)}" if peoples else "",
            f"What the player wants: {body.idea.strip()}" if body.idea.strip() else "",
            f"Already written by the player, and it stays:\n{json.dumps(mine, ensure_ascii=False)}" if mine else "",
            "Make the character.",
        ]
        made = await roles.ask(None, CASTER, "\n\n".join(p for p in parts if p), shape, 1100)
        person = {k: tidy(str(getattr(made, k)), 1200) for k in PERSON}
        person["age"] = str(max(restrictions.ADULT, made.age)) if made.age < 100000 else ""
        build = {k: getattr(made, k) for k, ids in lists.items() if getattr(made, k) in ids}
        skills = [s for s in dict.fromkeys(getattr(made, "best_skills", [])) if s in SKILL_NAMES["simple_d20"]]
        if skills:  # a model that names one twice still gives the usual four
            skills = [*skills, *(s for s in ("Perception", "Athletics", "Persuasion", "Stealth") if s not in skills)][:4]
        return {"person": {**person, **mine}, "build": build, "skills": dict(zip(skills, (2, 2, 1, 1))),
                "words": {k: tidy(getattr(made, k), 400) for k in ("good_at", "bad_at") if k in fields}}
