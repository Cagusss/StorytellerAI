"""Worlds over HTTP: the list, the editor, import with its checks, and help from the local model."""
import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from . import matter, restrictions, worldfile
from .atlas import GROUPS, from_story
from .images import ImageQueue, read_picture, write_card_prompt
from .roles import Roles, StructuredError
from .rules import ask_for_everything
from .store import Invalid, NotFound, Store
from .world import World, world_of

log = logging.getLogger("storyteller.worlds")

OPEN_LIST = 120  # ids of existing cards a model gets to link to


class NewWorld(BaseModel):
    name: str
    summary: str = ""
    tone: str = ""
    genre: str = ""


class WorldPatch(BaseModel):
    world: dict[str, Any] | None = None
    starts: list[dict[str, Any]] | None = None


class CardBody(BaseModel):
    card: dict[str, Any]


class MergeBody(BaseModel):
    keep: str
    gone: str


class ImportBody(BaseModel):
    """`mode` check changes nothing. `take`: ids of locked or edited cards that may be written over all the same."""

    files: list[Any]
    mode: Literal["check", "copy", "new", "update"] = "check"
    take: list[str] = []


class PictureBody(BaseModel):
    card: str
    prompt: str | None = None
    style: str | None = Field(None, max_length=40)  # for this one only; empty: the style of all pictures


class MissingBody(BaseModel):
    type: Literal[worldfile.TYPES]


class IdeaBody(BaseModel):
    type: str
    idea: str = ""
    card: dict[str, Any] | None = None  # fill in what this one leaves open


class OutlineBody(BaseModel):
    idea: str = ""
    near: str = ""  # id of a card to suggest neighbours of
    count: int = Field(8, ge=1, le=40)


class FactsWish(BaseModel):
    card: dict


class Planned(BaseModel):
    type: Literal[worldfile.TYPES]
    name: str = Field(description="The card's own name, such as Lanternhithe, never a type or a description")
    idea: str = Field(description="What it is and how it connects to the others, one sentence")


class Outline(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    name: str = Field("", description="Name of the world")
    summary: str = Field("", description="The world in at most 80 words")
    genre: str = ""
    tone: str = Field("", description="Mood and style in a few words")
    cards: list[Planned] = []


WRITER = """You write cards for the world of an interactive story. Each card is one lasting thing: a place, a person, a law, a creature.

- Fit the world and its existing cards. Be concrete and surprising rather than generic; give things a use in a story, such as a conflict, a need or a secret.
- summary: one or two sentences that make sense alone, at most 250 characters.
- description: 50 to 120 words of what anyone could learn openly. Hidden things go into secrets only.
- looks: only what can be seen, without names or story. For a person only the body: build, skin, hair, face. Their clothes go into usual_clothes; """ + restrictions.CARD_CLOTHED + """
- Write lasting facts, never what is going on right now.
- Refer to other cards only by an id from the list you are given. Leave a field empty when nothing fits.
""" + restrictions.WORLD_CARD_RULE + """
- Write in English."""
PLANNER = """You plan the cards of a world for an interactive story. Name what the world needs next, most important first.

- A good world has a few places inside each other, people who live there and want something, groups at odds, a law or two that matter, and something strange. Vary the types.
- Never plan a card that exists already, and never two for the same thing.
- Write in English."""


class Shape:
    """A card's own definition in place of a pydantic model, for `Roles.ask`."""

    def __init__(self, type_: str, ids: tuple = ()):
        self.type, self.ids = type_, ids

    def model_json_schema(self) -> dict:
        schema = json.loads(worldfile.for_model(self.type))
        data = schema["properties"]["data"]
        for name, field in data["properties"].items():
            link = field if field.get("type") == "string" else field.get("items", {})
            if not (kinds := re.match(r"\^\(?([a-z|]+)\)?\\\.", link.get("pattern", ""))):
                continue
            fitting = [i for i in self.ids if i.split(".")[0] in kinds[1].split("|")]
            if 0 < len(fitting) <= 80:  # only real cards can be named
                link.pop("pattern")
                link["enum"] = [*fitting, ""]
            elif name in data["required"]:
                data["required"].remove(name)
        return schema

    def guide(self) -> str:
        """What the fields inside `data` mean; `Roles` only explains the outer ones."""
        fields = json.loads(worldfile.for_model(self.type))["properties"]["data"]["properties"]
        return "\n".join(f"- {n}: {f['description']}" for n, f in fields.items() if f.get("description"))

    def model_validate_json(self, text: str) -> dict:
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ValueError("it isn't valid JSON") from exc
        if not isinstance(value, dict):
            raise ValueError("it isn't one card")
        return value


def pruned(value, schema: dict):
    """What fits the format; the rest of a model's answer is left out instead of refusing all of it."""
    if schema.get("type") == "object" and isinstance(value, dict):
        out = {k: new for k, v in value.items() if k in schema.get("properties", {}) and (new := pruned(v, schema["properties"][k])) not in (None, "", [], {})}
        return out if all(r in out for r in schema.get("required", [])) or "type" in schema.get("properties", {}) or schema.get("title") else None
    if schema.get("type") == "array" and isinstance(value, list):
        return [new for v in value if (new := pruned(v, schema.get("items", {}))) not in (None, "", [], {})]
    if schema.get("type") == "integer" and isinstance(value, (int, float)) and not isinstance(value, bool):
        value = int(value)
        value = max(schema.get("minimum", value), min(schema.get("maximum", value), value))
    return None if worldfile.faults(value, schema) else value


def one_card(state: dict, keep: str, gone: str) -> dict | None:
    """Two cards became one, so a story that has met both has one record too many. None: nothing to change."""
    group, hit = next(((g, k) for g in GROUPS for k, r in (state.get(g) or {}).items() if r.get("world_card") == gone), ("", ""))
    happened = gone in (state.get("happened") or [])
    if happened:
        state["happened"] = [*dict.fromkeys(keep if i == gone else i for i in state["happened"])]
    if not hit:
        return state if happened else None
    records = state[group]
    there = next((k for k, r in records.items() if r.get("world_card") == keep), None)
    if there is None:
        records[hit]["world_card"] = keep
        return state
    if group in ("characters", "locations"):
        world = World(**state)
        world.merge(there, hit) if group == "characters" else world.merge_places(there, hit)
        return world.model_dump()
    old = records.pop(hit)
    if group == "factions":
        records[there]["standing"] = records[there].get("standing") or old.get("standing", 0)
    elif group == "quests" and records[there].get("status") == "available":
        records[there]["status"] = old.get("status", "active")
    return state


def ready_made(store: Store, folder: Path) -> int:
    """The worlds that came with the app, for a start where there is nothing yet. Later they are only imported by hand."""
    if not folder.is_dir() or store.worlds() or store.list_stories():
        return 0
    there: set[str] = set()
    for file in sorted(folder.glob("*.world.json"), reverse=True):  # the newest is on top of the list, so they stand from A to Z
        try:
            head, cards, starts, problems = worldfile.join([json.loads(file.read_text(encoding="utf-8-sig"))])
            if problems or worldfile.check(head, cards, starts)[0] or head["id"] in there:
                continue
            there.add(store.create_world(head, cards, starts))
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("The world %s couldn't be read", file.name)
    return len(there)


def add_worlds(app: FastAPI, store: Store, roles: Roles, generator, view, pictures: ImageQueue) -> None:
    def known(world_id: str, card_id: str) -> dict:
        card = store.atlas(world_id).cards.get(card_id)
        if card is None:
            raise NotFound("That card no longer exists.")
        return card

    def report(world_id: str) -> dict:
        atlas = store.atlas(world_id)
        problems, warnings = worldfile.check(atlas.head, list(atlas.cards.values()), atlas.starts)
        return {"problems": problems, "warnings": warnings}

    def taken(world_id: str) -> set[str]:
        return {*store.atlas(world_id).cards, *store.hidden_ids(world_id)}

    def free_id(name: str) -> str:
        return worldfile.slug("lore", name, ()).removeprefix("lore.")

    def must_fit(card: dict, atlas) -> None:
        faults = worldfile.card_faults(card)
        faults += [f"refers to {r}, which doesn't exist" for r in dict.fromkeys(worldfile.refs(card)) if r not in atlas.cards and r != card.get("id")]
        if card.get("type") == "location" and card["id"] in [worldfile.parent(card), *atlas.around(worldfile.parent(card))]:
            faults.append("a place can't be inside itself")
        if faults:
            raise Invalid(f"{card.get('name') or 'This card'}: {'. '.join(faults[:4])}.")

    @app.get("/api/worlds")
    async def list_worlds():
        return store.worlds()

    @app.get("/api/worlds/schema")
    async def schema():
        return {"types": worldfile.SCHEMA["$defs"], "world": worldfile.HEAD, "start": worldfile.START}

    @app.post("/api/worlds", status_code=201)
    async def create(body: NewWorld):
        name = " ".join(body.name.split())
        if not name:
            raise Invalid("Give the world a name.")
        text = body.summary.strip()
        head = worldfile.tidy({"id": free_id(name), "name": name, "summary": text[:900] or f"The world of {name}.", "tone": body.tone, "genre": body.genre})
        head.pop("data", None)
        cards = [{"type": "lore", "id": "lore.setting", "name": "The setting", "summary": text[:299], "description": text, "use": "always", "origin": "author", "data": {}}] if len(text) > 900 else []
        return store.world(store.create_world(head, cards, []))

    @app.post("/api/worlds/import")
    async def import_world(body: ImportBody):
        head, cards, starts, problems = worldfile.join(body.files)
        warnings: list[dict] = []
        if not problems:
            problems, warnings = worldfile.check(head, cards, starts)
        there = next((w for w in store.worlds() if w["id"] == head.get("id")), None)
        answer = {"problems": problems[:200], "problem_count": len(problems), "warnings": warnings[:100], "name": head.get("name", ""), "summary": head.get("summary", ""), "cards": len(cards), "starts": len(starts),
                  "exists": there["head"]["name"] if there else "", "new": [], "changed": [], "id": ""}
        if problems:
            if body.mode != "check":
                raise Invalid("The file has problems, so nothing was imported.")
            return answer
        if there:
            old = store.world(there["id"])
            mine = {c["id"]: c for c in old["cards"]}
            for card in cards:
                if card["id"] not in mine:
                    answer["new"].append(card["id"])
                elif fields := worldfile.differences(mine[card["id"]], card):
                    guard = "locked" if mine[card["id"]].get("locked") else "edited" if old["marks"][card["id"]]["edited"] else ""
                    answer["changed"].append({"id": card["id"], "name": card["name"], "guard": guard, "fields": fields})
        if body.mode == "check":
            return answer
        if body.mode == "copy" or not there:
            name = f"{head['name']} (copy)" if there else head["name"]
            answer["id"] = store.create_world({**head, "name": name}, cards, starts)
            return answer
        changed = {c["id"] for c in answer["changed"] if body.mode == "update" and (not c["guard"] or c["id"] in body.take)}
        put = [c for c in cards if c["id"] in changed or c["id"] in answer["new"]]
        merged = {c["id"]: c for c in [*mine.values(), *put]}
        openings = old["starts"]
        if body.mode == "update":  # openings made in the app stay
            openings = [*starts, *(s for s in old["starts"] if s["name"] not in {n["name"] for n in starts})]
        left = worldfile.check(old["world"], list(merged.values()), openings)[0]
        if left:
            raise Invalid(f"Together with your cards that doesn't fit: {left[0]['card']} {left[0]['text']}. Nothing was imported.")
        store.change_world(there["id"], head=head if body.mode == "update" else None, starts=openings, put=put, edited=False)
        answer["id"] = there["id"]
        return answer

    @app.get("/api/worlds/{world_id}")
    async def get_world(world_id: str):
        return {**store.world(world_id), **report(world_id)}

    @app.patch("/api/worlds/{world_id}")
    async def change_world(world_id: str, body: WorldPatch):
        atlas = store.atlas(world_id)
        head = None
        if body.world is not None:
            head = worldfile.tidy({**body.world, "id": world_id})
            head.pop("data", None)
            if faults := worldfile.faults(head, worldfile.HEAD):
                raise Invalid(f"{'. '.join(faults[:4])}.")
        starts = None
        if body.starts is not None:
            starts = [worldfile.tidy(s) for s in body.starts]
            faults = [f for s in starts for f in worldfile.faults(s, worldfile.START)] + [f"{r} doesn't exist" for s in starts for r in worldfile.refs(s) if r not in atlas.cards]
            if faults:
                raise Invalid(f"The opening: {'. '.join(faults[:4])}.")
        store.change_world(world_id, head=head, starts=starts)
        return {**store.world(world_id), **report(world_id)}

    @app.delete("/api/worlds/{world_id}", status_code=204)
    async def delete_world(world_id: str):
        for story in store.world(world_id)["stories"]:
            generator.require_idle(story["id"])
        pictures.hand_down(world_id)
        store.delete_world(world_id)

    @app.get("/api/worlds/{world_id}/export")
    async def export_world(world_id: str):
        w = store.world(world_id)
        body = {"format": worldfile.FORMAT, "format_version": worldfile.VERSION, "world": w["world"], "cards": w["cards"], "starts": w["starts"]}
        return JSONResponse(body, headers={"Content-Disposition": f'attachment; filename="{world_id}.world.json"'})

    @app.post("/api/worlds/{world_id}/cards", status_code=201)
    async def add_card(world_id: str, body: CardBody):
        card = worldfile.tidy(body.card)
        if card.get("type") not in worldfile.TYPES:
            raise Invalid("Pick what kind of card it is.")
        card = {**card, "id": worldfile.slug(card["type"], str(card.get("name") or "card"), taken(world_id)), "origin": card.get("origin", "author")}
        must_fit(card, store.atlas(world_id))
        store.change_world(world_id, put=[card], edited=True)
        return {**store.world(world_id), "id_of_card": card["id"], **report(world_id)}

    @app.put("/api/worlds/{world_id}/cards/{card_id}")
    async def save_card(world_id: str, card_id: str, body: CardBody):
        """The story follows from its next turn."""
        old = known(world_id, card_id)
        card = {**worldfile.tidy(body.card), "id": card_id, "type": old["type"], "origin": old.get("origin", "author")}
        must_fit(card, store.atlas(world_id))
        store.change_world(world_id, put=[card], edited=True)
        return {**store.world(world_id), **report(world_id)}

    @app.delete("/api/worlds/{world_id}/cards/{card_id}")
    async def delete_card(world_id: str, card_id: str):
        known(world_id, card_id)
        can_go(world_id, card_id)
        pictures.hand_down(world_id, card_id)
        drop(world_id, card_id, "")
        return {**store.world(world_id), **report(world_id)}

    def can_go(world_id: str, card_id: str) -> None:
        if start := next((s for s in store.atlas(world_id).starts if s["location"] == card_id), None):
            raise Invalid(f"The opening “{start['name']}” begins there. Change or remove the opening first.")

    def drop(world_id: str, gone: str, instead: str, *also: dict) -> None:
        """Take a card out and point whatever refers to it elsewhere, or nowhere."""
        atlas = store.atlas(world_id)
        swap = {gone: instead}
        put = [new for c in [*(c for i, c in atlas.cards.items() if i not in {a["id"] for a in also}), *also]
               if c["id"] != gone and ((new := worldfile.swap_refs(c, swap)) != c or c in also)]
        put = [worldfile.tidy(c) for c in put]
        store.change_world(world_id, starts=worldfile.swap_refs(atlas.starts, swap), put=put, remove=[gone], edited=None, swap=swap)
        if also:
            store.change_world(world_id, put=[c for c in put if c["id"] in {a["id"] for a in also}], edited=True)

    @app.post("/api/worlds/{world_id}/merge")
    async def merge(world_id: str, body: MergeBody):
        """Two cards for one thing. `keep` wins, the other fills its gaps."""
        keep, gone = known(world_id, body.keep), known(world_id, body.gone)
        if body.keep == body.gone or keep["type"] != gone["type"]:
            raise Invalid("Pick another card of the same kind.")
        stories = [s["id"] for s in store.world(world_id)["stories"]]
        for story_id in stories:
            generator.require_idle(story_id)
        atlas = store.atlas(world_id)
        data = {**(gone.get("data") or {}), **(keep.get("data") or {})}
        lists = {k: [*(keep.get(k) or []), *(x for x in gone.get(k) or [] if x not in (keep.get(k) or []))] for k in ("secrets", "tags", "links")}
        names = [n for n in dict.fromkeys([*keep.get("aliases", []), gone["name"], *gone.get("aliases", [])]) if n != keep["name"]]
        card = worldfile.tidy({**gone, **keep, **lists, "aliases": names, "data": data})
        # What lies between the two would be inside itself.
        around = [p for c in (keep, gone) if (p := worldfile.parent(c)) and not {body.keep, body.gone} & {*atlas.around(p)}]
        card["data"].pop("parent", None)
        if around:
            card["data"]["parent"] = around[0]
        card["links"] = [x for x in card.get("links", []) if x["to"] not in (body.gone, body.keep)]
        drop(world_id, body.gone, body.keep, worldfile.tidy(card))
        shown = pictures.shown(world_id).get(body.keep)
        store.move_world_images(world_id, body.gone, body.keep)
        if shown:
            pictures.pick(shown["id"])
        for story_id in stories:
            store.map_states(story_id, lambda state: one_card(state, body.keep, body.gone))
        return {**store.world(world_id), **report(world_id)}

    # --- pictures of the cards ---

    def all_pictures(world_id: str) -> list[dict]:
        return [{**pictures.view(i), "params": {k: v for k, v in i["params"].items() if k == "style"}} for i in store.world_images(world_id)]

    @app.get("/api/worlds/{world_id}/images")
    async def world_pictures(world_id: str):
        store.atlas(world_id)
        return all_pictures(world_id)

    @app.post("/api/worlds/{world_id}/images", status_code=201)
    async def draw_card(world_id: str, body: PictureBody):
        return pictures.view(pictures.add_for_card(world_id, body.card, body.prompt, body.style))

    @app.post("/api/worlds/{world_id}/images/prompt")
    async def card_prompt(world_id: str, body: PictureBody):
        return {"prompt": await write_card_prompt(roles, store.atlas(world_id), body.card)}

    @app.post("/api/worlds/{world_id}/images/missing")
    async def draw_missing(world_id: str, body: MissingBody):
        pictures.add_missing(world_id, body.type)
        return all_pictures(world_id)

    @app.delete("/api/worlds/{world_id}/images/waiting")
    async def stop_drawing(world_id: str):
        store.atlas(world_id)
        await pictures.stop_waiting(world_id)
        return all_pictures(world_id)

    @app.put("/api/worlds/{world_id}/cards/{card_id}/picture")
    async def own_picture(world_id: str, card_id: str, request: Request):
        """The body is the picture itself."""
        known(world_id, card_id)
        pictures.keep_for_world(world_id, card_id, read_picture(await request.body()), "Your own picture")
        return all_pictures(world_id)

    @app.get("/api/worlds/{world_id}/pictures.zip")
    def save_pictures(world_id: str):
        store.atlas(world_id)
        file = pictures.pack(world_id)
        return FileResponse(file, media_type="application/zip", filename=f"{world_id}.pictures.zip", background=BackgroundTask(file.unlink, missing_ok=True))

    @app.put("/api/worlds/{world_id}/pictures.zip")
    async def load_pictures(world_id: str, request: Request):
        store.atlas(world_id)
        pictures.folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=pictures.folder, prefix="import-", suffix=".zip", delete=False) as out:
            file = Path(out.name)
            try:
                async for piece in request.stream():
                    out.write(piece)
            except BaseException:
                out.close()
                file.unlink(missing_ok=True)
                raise
        try:
            return {**pictures.unpack(world_id, file), "images": all_pictures(world_id)}
        finally:
            file.unlink(missing_ok=True)

    # --- help from the model ---

    def context(atlas, near: str = "") -> str:
        cards = list(atlas.cards.values())
        if near in atlas.cards:  # what is linked to it first
            close = {near, *worldfile.refs(atlas.cards[near]), *(c["id"] for c in cards if near in worldfile.refs(c))}
            cards.sort(key=lambda c: c["id"] not in close)
        else:
            cards.sort(key=lambda c: c.get("use") != "always")
        listed = "\n".join(f"- {c['id']}: {c['name']}" + (f". {c['summary'][:140]}" if i < 25 else "") for i, c in enumerate(cards[:OPEN_LIST]))
        tone = atlas.head.get("tone")
        return f"The world: {atlas.heading()}\n" + (f"Tone: {tone}\n" if tone else "") + f"\nExisting cards:\n{listed or 'none yet'}"

    @app.post("/api/worlds/{world_id}/suggest")
    async def suggest(world_id: str, body: IdeaBody):
        """One card written by the local model. It isn't saved; the player looks at it first."""
        if body.type not in worldfile.TYPES:
            raise Invalid("Pick what kind of card it is.")
        atlas = store.atlas(world_id)
        mine = worldfile.tidy(body.card) if body.card else {}
        # What the editor put into a new card only because the format needs something there.
        if mine and mine.get("summary") == mine.get("name"):
            mine.pop("summary", None)
        if mine:
            stub = {"role": "stranger", "kind": "other", "rule": mine.get("name")}
            mine["data"] = {k: v for k, v in mine.get("data", {}).items() if stub.get(k, v is None) != v}
        told = json.dumps({k: v for k, v in mine.items() if k not in ("id", "origin", "locked", "use")}, ensure_ascii=False) if mine else ""
        shape = Shape(body.type, (*atlas.cards,))
        answer = await roles.ask(
            None, f"{WRITER}\n\nFields of data:\n{shape.guide()}", f"{context(atlas, mine.get('id', ''))}\n\nWrite one card of the type “{body.type}”. {f'The idea: {body.idea}' if body.idea.strip() else ''}"
            + (f"\nKeep everything this card already says, and fill in what it leaves open:\n{told}" if told else ""), shape, 2200)
        made = pruned(answer, worldfile.SCHEMA["$defs"][body.type]) or {}
        gone = {r: "" for r in worldfile.refs(made) if r not in atlas.cards or r == mine.get("id")}
        made = worldfile.tidy(worldfile.swap_refs(made, gone)) if gone else worldfile.tidy(made)
        if (summary := answer.get("summary")) and "summary" not in made and isinstance(summary, str):
            made["summary"] = summary[:299].rsplit(" ", 1)[0] + "…"
        made |= {"type": body.type, "origin": "generated"}
        for name in ("id", "locked", "use", "rules"):
            made.pop(name, None)
        filled = {**made, **{k: v for k, v in mine.items() if k != "data"}, "data": {**made.get("data", {}), **mine.get("data", {})}}
        filled.setdefault("name", " ".join(body.idea.split())[:80] or f"New {body.type}")
        filled.setdefault("summary", " ".join((filled.get("description") or filled["name"]).split())[:290])
        return worldfile.tidy(filled)

    @app.post("/api/worlds/{world_id}/facts")
    async def facts(world_id: str, body: FactsWish):
        """The facts of a quest, for the player to look at. Nothing is saved."""
        atlas, card = store.atlas(world_id), worldfile.tidy(body.card)
        if card.get("type") != "quest":
            raise Invalid("Only quests have facts to work out.")
        near = [r for r in dict.fromkeys(worldfile.refs(card)) if r in atlas.cards and r != card.get("id")][:12]
        told = json.dumps({k: v for k, v in card.items() if k in ("name", "summary", "description", "secrets")} | {k: v for k, v in card.get("data", {}).items() if k not in ("matter", "truth")}, ensure_ascii=False)
        about = f"World: {atlas.heading()}\n{(atlas.cards.get('lore.setting') or {}).get('description', '')[:2500]}\n\nThe card of the quest: {told}" + (
            "\n\nWhat it is linked to:\n" + "\n".join(f"- {atlas.text(r, 600)}" for r in near) if near else "") + "\n\nThe player's character isn't known yet, so say nothing about who they are."
        at = matter.fresh()
        await matter.work_out(roles, None, matter.writer(matter.QUEST_WRITER, roles.values()), matter.QuestFacts, about, f'Settle the facts of the quest "{card.get("name", "")}".', at)
        if not at["text"][0]:
            raise StructuredError("Your model wrote nothing usable. Try again.")
        return {"matter": at["text"][0], "truth": at["text"][1]}

    async def plan(system_note: str, count: int, existing) -> dict:
        answer = await roles.ask(None, PLANNER, f"{system_note}\n\nPlan {count} cards.", Outline, 300 + 60 * count)
        seen, cards = {*existing}, []
        for card in answer.cards:
            name = worldfile.bare(card.name)
            if name and name not in seen:
                seen.add(name)
                cards.append({**card.model_dump(), "name": " ".join(card.name.split())[:120]})
        return {**answer.model_dump(exclude={"cards"}), "cards": cards[:count]}

    @app.post("/api/worlds/plan")
    async def plan_world(body: OutlineBody):
        """A whole world from an idea: what it is, and which cards to write. Nothing is saved yet."""
        if not body.idea.strip():
            raise Invalid("Write what the world should be like.")
        return await plan(f"Make a new world out of this idea:\n\n{body.idea.strip()}\n\nIts name, its summary and every card must grow out of that idea. Don't change its setting, climate or time.", body.count, ())

    @app.post("/api/worlds/{world_id}/plan")
    async def plan_more(world_id: str, body: OutlineBody):
        atlas = store.atlas(world_id)
        note = context(atlas, body.near)
        if body.near in atlas.cards:
            note += f"\n\nPlan cards closely related to this one: {atlas.text(body.near)}"
        if body.idea.strip():
            note += f"\n\nWhat is wanted: {body.idea.strip()}"
        return await plan(note, body.count, {n for w in atlas.cards.values() for n in map(worldfile.bare, (w["name"], *w.get("aliases", [])))})

    # --- a story and its world ---

    @app.post("/api/stories/{story_id}/world")
    async def world_from_story(story_id: str):
        """A story without a world gets one, made from its records."""
        generator.require_idle(story_id)
        story = store.get_story(story_id)
        if story["world_id"]:
            raise Invalid("This story already belongs to a world.")
        head, cards, ties = from_story(story, world_of(story))
        world_id = store.create_world({"id": free_id(head["name"]), **head}, cards, [])
        store.join_world(story_id, world_id)
        store.tie(story_id, store.atlas(world_id), ties)
        return view(store.get_story(story_id))

    @app.post("/api/stories/{story_id}/world/add")
    async def add_found(story_id: str, keys: list[str]):
        """What the story found, when the player wants to be asked first."""
        generator.require_idle(story_id)
        store.found_in_play(story_id, {*keys})
        return view(store.get_story(story_id))
