"""HTTP API plus the built frontend, served by one process."""
import asyncio
import base64
import json
import os
import random
import re
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .ask import Asker
from .cards import CardMaker, card_of
from .config import Config
from .facts import TO_SETTLE, Fact, Kind, State
from .power import Pages, add_power
from .backups import Backups, add_backups, clear_deleted
from .storage import add_storage
from .installer import Installer, add_installer
from .own_ollama import OwnOllama
from .parts import Places
from .package import take_over, this_pc
from . import options as ways
from .fit import Fit
from .generation import Busy, Generator
from .game import SIMPLE_MOVES, Game, suggest_sheet
from . import bonds, calls, clothes, library, party, referee, resources, restrictions
from .comfy import ComfyHost
from .images import ForgeHost, ImageError, ImageQueue, read_picture, write_prompt
from .llm import ChatRequest, LLMClient, LLMError
from .ollama import OllamaClient
from .prompts import SetupTooLong, build_prompt, last_first
from .roles import Profile, Roles
from .rules import SKILL_NAMES, Difficulty, Edge, Judgement, Mode
from . import picture_styles, retell, styles
from .settings import check_changes, describe
from .store import EXPORT_FORMAT, EXPORT_VERSION, Invalid, NotFound, Store
from .systems import DRAFTS, ENGINES, built, engine
from .voices import SecondHost, VoiceHost, Voices, add_voices
from .videos import VideoBody, Videos
from .world import Item, Person, Situation, World, awake_here, keep_edited, new_id, sheet_under, time_told, world_of
from .makers import add_makers
from .worlds import add_worlds
from . import atlas, matter, memory

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Overrides = dict[str, Any]


class Player(BaseModel):
    name: Name
    description: str = ""
    sheet: dict[Mode, dict] = {}


class StoryFields(BaseModel):
    title: Name
    world: str = ""
    tone: str = ""
    opening: str = ""
    rules_mode: Mode = "simple_d20"


FACTS = matter.LONGEST


class NewStory(StoryFields):
    player: Player
    character: library.Saved | None = None  # who the player plays; the name and description above still count
    library_id: str = ""
    settings: Overrides = {}
    world_id: str | None = None
    start: int | None = None  # which of the world's openings; its text goes into `opening`
    matter: str = Field("", max_length=FACTS)  # the facts behind an opening that is in no world
    truth: str = Field("", max_length=FACTS)


class PlayerPatch(BaseModel):
    name: Name = ""
    description: str = ""


class StoryPatch(BaseModel):
    """Only the fields that are sent are changed."""

    title: Name = ""
    world: str = ""
    tone: str = ""
    opening: str = ""
    rules_mode: Mode = "simple_d20"
    player: PlayerPatch | None = None


class Line(BaseModel):
    """One row of what the player says. `to` is the card of the person it is meant for, or empty."""

    to: str = Field("", max_length=80)
    text: str = Field(max_length=4000)


class ReplyTo(BaseModel):
    """Yes or no to an offered quest."""

    quest: str = Field(max_length=80)
    yes: bool


class Action(BaseModel):
    action: Literal["do", "say", "story", "continue", "retry"]
    text: str = ""
    uses: list[dict[str, Any]] = []  # picked in the actions window
    lines: list[Line] = Field([], max_length=40)  # Say: the text again, row by row, with who each is spoken to
    reply_to: ReplyTo | None = None

    @model_validator(mode="after")
    def needs_text(self):
        self.text = self.text.strip()
        if self.action in ("do", "say", "story") and not self.text and not self.uses:
            raise ValueError("Write something first.")
        return self


class FactsBody(BaseModel):
    """What is really going on: what is said openly, and what the player still has to find out."""

    matter: str = Field(max_length=6000)
    truth: str = Field("", max_length=6000)


class TextBody(BaseModel):
    text: NonBlank


class VersionBody(BaseModel):
    index: int


class SettingsBody(BaseModel):
    """`values` are saved; keys in `reset` go back to the default (or, for a story, to the global value)."""

    values: Overrides = {}
    reset: list[str] = []


class ImageBody(BaseModel):
    kind: Literal["entry", "scene", "character", "location"]
    turn_id: int | None = None
    subject: str | None = None
    prompt: str | None = None
    style: str | None = Field(None, max_length=40)  # for this one only; empty: the style of the story
    framing: Literal["face", "shoulders", "three_quarter", "whole"] | None = None  # for a portrait; empty: as in the settings
    same_face: bool = False  # a portrait guided by the one they have
    like: str | None = None  # an earlier version of the same picture: the same people are in it
    right_now: bool = False  # a portrait of how they are at this moment in the story


class UseBody(BaseModel):
    kind: Literal["character", "location"]
    subject: str


class RollBody(BaseModel):
    skill: str
    difficulty: Difficulty = "medium"
    edge: Edge = "none"


class OptionsBody(BaseModel):
    before: list[str] = []  # already shown, so that new ones differ
    more: bool = False  # to stand with those, not in their place


class BuildBody(BaseModel):
    class_id: str
    species: str = ""  # 5e
    ancestry: str = ""  # Pathfinder
    background: str = ""
    level: Annotated[int, Field(ge=1, le=20)] = 1


class DraftBody(BaseModel):
    sheet: dict
    gear: dict | None = {}  # None: they already own `items`
    items: dict[str, Item] = {}
    pick: str = ""  # "all" or the key of one choice: the app picks
    before: dict | None = None  # when a level is gained
    anything: bool = False  # may break the rules


class LevelBody(BaseModel):
    choices: dict[str, list[str]] = {}
    skills: dict[str, Annotated[int, Field(ge=-5, le=10)]] = {}
    roll_hp: bool = False
    anything: bool = False


class FactBody(BaseModel):
    kind: Kind = "other"
    text: str = Field("", max_length=600)
    who: list[str] = Field([], max_length=12)
    where: str = Field("", max_length=120)
    reason: str = Field("", max_length=300)
    other_words: list[str] = Field([], max_length=12)
    known_by: list[str] = Field([], max_length=40)
    state: State = "true"
    pinned: bool = False


class MemoryBody(BaseModel):
    text: str = Field("", max_length=3000)


class ImproveBody(BaseModel):
    picked: list[str]
    teacher: bool = False  # the Force costs half as much with one
    anything: bool = False


class PartyBody(BaseModel):
    action: Literal["join", "leave", "order"]
    order: party.Order = party.Order()


class PlayBody(BaseModel):
    character: library.Saved
    library_id: str = ""


CardPart = Literal["looks", "usual_clothes", "wears", "personality", "speech", "goals", "secrets"]


class SaveBody(BaseModel):
    replace: str = ""  # the library entry to write over; empty: a new one


class CharacterFile(BaseModel):
    format: Literal[library.FORMAT]
    version: Literal[library.VERSION]
    character: library.Saved
    picture: str = ""  # base64


class RestBody(BaseModel):
    kind: Literal["short", "long"]
    dice: Annotated[int, Field(ge=0, le=20)] | None = None  # hit dice to spend


class TestShape(BaseModel):
    animal: str
    legs: int


class ImportVersion(BaseModel):
    text: str
    model: str | None = None
    rules_mode: Mode
    stopped: bool = False
    state_snapshot: dict | None = None
    meta: dict | None = None
    created_at: str | None = None
    edited_at: str | None = None


class ImportTurn(BaseModel):
    seq: int
    kind: Literal["opening", "narrator", "do", "say", "story"]
    active_version: int = 0
    versions: Annotated[list[ImportVersion], Field(min_length=1)]

    @model_validator(mode="after")
    def active_exists(self):
        if not 0 <= self.active_version < len(self.versions):
            raise ValueError("active_version is out of range")
        return self


class ImportSwitch(BaseModel):
    after_seq: int
    from_mode: Mode
    to_mode: Mode
    created_at: str | None = None


class ImportFile(BaseModel):
    format: Literal[EXPORT_FORMAT]
    version: Literal[1, EXPORT_VERSION]
    story: StoryFields
    settings: Overrides = {}
    world_id: str | None = None
    base_state: dict = {}
    player: Player
    turns: list[ImportTurn] = []
    rules_switches: list[ImportSwitch] = []

    @model_validator(mode="before")
    @classmethod
    def from_version_1(cls, data: Any):
        """Version 1 kept the model inside the story."""
        if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("story"), dict):
            model = data["story"].get("model")
            data = {**data, "settings": {"models.narrator": model} if model else {}}
        return data

    @model_validator(mode="after")
    def turns_in_order(self):
        seqs = [t.seq for t in self.turns]
        if seqs != sorted(set(seqs)):
            raise ValueError("turns are out of order")
        return self

    @model_validator(mode="after")
    def states_can_be_read(self):
        """Checked before anything is saved, or a damaged file would leave a story that can't be opened."""
        for state in (self.base_state, *(v.state_snapshot for t in self.turns for v in t.versions)):
            World(**(state or {}))
        return self


def decoded(text: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except ValueError as exc:
        raise Invalid("The picture in that file is damaged.") from exc


class Asked(BaseModel):
    question: Annotated[str, Field(max_length=1000)]
    answer: Annotated[str, Field(max_length=8000)]


class QuestionBody(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    earlier: Annotated[list[Asked], Field(max_length=20)] = []


class CopyBody(BaseModel):
    until: int | None = None  # the last entry it has; None: all of them


def quiet_hang_up(loop, context: dict) -> None:
    """On Windows, Python reports a page or program that hung up first as an error, with a long trace. Nothing is wrong then."""
    if isinstance(context.get("exception"), ConnectionResetError) and "_call_connection_lost" in f"{context.get('message')} {context.get('handle')}":
        return
    loop.default_exception_handler(context)


def create_app(
    config: Config | None = None, client: LLMClient | None = None, host: ForgeHost | None = None,
    dice: random.Random | None = None, video_host: ComfyHost | None = None, web=None, voice_hosts: tuple[VoiceHost, VoiceHost] | None = None,
) -> FastAPI:
    config = config or Config()
    if config.problem:
        raise RuntimeError(config.problem)  # serve.py says it on a page instead
    store = Store(config.db_path)
    take_over(store)
    this_pc(store)
    llm = client or OllamaClient(config.ollama_url)
    roles = Roles(store, llm)
    game = Game(roles, dice)
    luck = dice or random.SystemRandom()
    cards = CardMaker(store, roles)
    generator = Generator(store, llm, roles, game, cards)
    host = host or ForgeHost(config)
    queue = ImageQueue(store, roles, llm, generator, host, config.db_path.parent / "images")
    videos = Videos(queue, video_host or ComfyHost(config))
    voices = Voices(store, roles, llm, generator, queue, *(voice_hosts or (VoiceHost(config), SecondHost(config))), config.db_path.parent / "voices", config.work / "speech")
    own_ollama = OwnOllama(Places(config.db_path.parent, config.work), llm, roles, config.ollama_url, bool(client) or "STORYTELLER_OLLAMA_URL" in os.environ)
    installer = Installer(config, store, roles, llm, generator, queue, videos, own_ollama, web)
    cards.on_finished = queue.on_new_card

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        choosing = asyncio.create_task(own_ollama.settle())
        asyncio.get_running_loop().set_exception_handler(quiet_hang_up)
        clear_deleted(store, queue)
        backups.start()
        queue.start()
        await installer.start()
        yield
        await installer.close()
        choosing.cancel()
        await backups.close()
        await storage.close()
        await queue.close()
        await asker.stop_all()
        await generator.stop_all()
        await fit.stop()
        await llm.close()
        await own_ollama.stop()

    app = FastAPI(title="StorytellerAI", lifespan=lifespan)
    # Refuses other host names, so a website can't reach this server through DNS tricks.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def fail(status: int, code: str):
        async def handler(_: Request, exc: Exception):
            return JSONResponse({"code": code, "detail": str(exc)}, status_code=status)
        return handler

    app.add_exception_handler(NotFound, fail(404, "not_found"))
    app.add_exception_handler(Invalid, fail(400, "invalid"))
    app.add_exception_handler(SetupTooLong, fail(400, "context_too_small"))
    app.add_exception_handler(Busy, fail(409, "busy"))

    app.add_exception_handler(ImageError, fail(502, "image_error"))
    app.add_exception_handler(ValueError, fail(400, "invalid"))

    @app.exception_handler(LLMError)
    async def llm_error(_: Request, exc: LLMError):
        return JSONResponse({"code": exc.code, "detail": str(exc)}, status_code=exc.status)

    def view(story: dict) -> dict:
        def shown(version: dict) -> dict:
            """The edits behind a change stay here; they can hold secrets of removed cards."""
            changes = (version.get("meta") or {}).get("changes")
            if not changes:
                return version
            slim = [{**{k: v for k, v in c.items() if k != "edits"}, **({"can_undo": True} if c.get("edits") else {})} if isinstance(c, dict) else c for c in changes]
            return {**version, "meta": {**version["meta"], "changes": slim}}

        home = story.get("atlas")
        return {
            **{k: v for k, v in story.items() if k != "atlas"},
            "world_name": home.head["name"] if home else "",
            "waiting": atlas.waiting(story["state"]) if home else [],
            "turns": [{**t, "versions": [shown(v) for v in t["versions"]]} for t in story["turns"]],
            "state": (world := world_of(story)).model_dump(),
            "bonds": bonds.shown(world),
            "clothes_in_looks": [k for k, card in (("player", world.player), *world.characters.items()) if clothes.mixed(card)],
            "generating": generator.is_running(story["id"]),
            "narrator": roles.values(story["id"])["models.narrator"],
        }

    asker = Asker(store, roles, generator)

    async def before_start(story_id: str) -> None:
        await asker.stop(story_id)
        voices.warm_up(story_id)

    generator.before_start = before_start
    add_voices(app, voices)

    @app.post("/api/stories/{story_id}/ask")
    async def ask_about_rules(story_id: str, body: QuestionBody):
        """A question of the player about rules and rolls. Nothing of it is saved."""
        return await asker.ask(story_id, body.question, [(e.question, e.answer) for e in body.earlier])

    @app.post("/api/stories/{story_id}/ask/stop")
    async def stop_asking(story_id: str):
        return {"stopped": await asker.stop(story_id)}

    add_worlds(app, store, roles, generator, view, queue)
    add_makers(app, store, roles, luck)

    @app.get("/api/bonds")
    async def everyday():
        """What a day can hold, for the panel with everyday life."""
        return {"energy": bonds.ENERGY, "activities": bonds.DATA["activities"], "projects": bonds.DATA["projects"], "lines": bonds.DATA["example_lines"]}

    add_power(app, store, roles, llm, cards, generator, queue, videos, config.dist_dir)
    add_installer(app, installer)
    app.state.cards = cards
    storage = add_storage(app, config, cards, generator, queue)
    backups = Backups(store, lambda: generator.idle.is_set() and not storage.still, lambda: roles.values()["interface.daily_backup"])
    add_backups(app, store, backups, queue)

    # --- models ---

    @app.get("/api/models")
    async def models():
        found = []
        for info in await llm.list_models():
            saved = store.get_profile(info.name)
            found.append({
                **asdict(info), "profile": roles.profile(info).model_dump(),
                "customized": saved["profile"] is not None, "test": saved["test"],
            })
        return found

    @app.get("/api/resources")
    async def what_runs():
        """For the bar with the resources, which asks only while it is open."""
        doing = [calls.running(p) for p in llm.doing]
        if image := queue.making():
            doing.append("Making a video" if image["media"] == "video" else "Making a picture")
        if working := voices.doing():
            doing.append(working)
        models, pc = await asyncio.gather(llm.in_memory(), asyncio.to_thread(resources.look))
        return {**pc, "models": models, "doing": list(dict.fromkeys(doing))}

    fit = app.state.fit = Fit(roles, llm, lambda: generator.idle.is_set() and not cards.busy and not llm.card.drawing)
    generator.sizing = lambda: fit.running

    @app.get("/api/models/best-size")
    async def best_size():
        return fit.job

    @app.post("/api/models/best-size")
    async def find_best_size(name: str):
        """Loads the model with one size after another. Only when nothing else needs it."""
        info = await llm.require_model(name)
        if fit.running:
            raise Busy("It is already looking for the best size of a model.")
        if not fit.idle():
            raise Busy("The model or the graphics card is busy. Try again when the story is quiet.")
        return fit.start(info)

    @app.delete("/api/models/best-size")
    async def stop_best_size():
        await fit.stop()
        return fit.job

    # Model names contain slashes and colons, so they travel as a query parameter.
    @app.put("/api/models/profile")
    async def save_profile(name: str, body: Profile):
        info = await llm.require_model(name)
        if info.context_length and body.num_ctx > info.context_length:
            raise Invalid(f"This model supports at most {info.context_length:,} tokens of context.")
        store.save_profile(name, profile=body.model_dump())
        return {"ok": True}

    @app.delete("/api/models/profile")
    async def reset_profile(name: str):
        store.reset_profile(name)
        return {"ok": True}

    @app.post("/api/models/test")
    async def test_model(name: str):
        """Checks what the app needs from a model and remembers the answer."""
        info = await llm.require_model(name)
        profile = roles.profile(info)
        result: dict = {"streaming": False, "thinking": "none", "json": "failed", "tokens_per_second": None}
        think = "thinking" in info.capabilities
        chunks, saw_thinking, text = 0, False, ""
        request = ChatRequest(
            name, [{"role": "user", "content": "Write two sentences about a lighthouse at dawn."}],
            1500 if think else 150, profile.options(), think, profile.keep_alive,
        )
        async for chunk in llm.chat(request):
            chunks += bool(chunk.text)
            saw_thinking = saw_thinking or chunk.thinking
            text += chunk.text
            if chunk.done:
                result["tokens_per_second"] = chunk.stats.get("tokens_per_second")
        result["streaming"] = chunks > 1
        if "<think" in text or "</think" in text:
            result["thinking"] = "inline"
        elif saw_thinking:
            result["thinking"] = "separate"
        question = ("Answer the question.", "Which animal is a spider, and how many legs does it have?", TestShape, 200)
        for native, label in ((True, "native"), (False, "prompt")):
            try:
                # The first round must succeed in JSON mode itself, without falling back.
                answer = await (roles.ask_native if native else roles.ask_in_prompt)(info, profile, *question)
                if answer.legs == 8:
                    result["json"] = label
                    break
            except (ValueError, LLMError):
                continue
        store.save_profile(name, test=result)
        return result

    # --- settings ---

    @app.get("/api/settings")
    async def get_settings():
        return {**describe(), "values": store.get_settings(), "styles": {**styles.describe(), "own": store.styles()}, "picture_styles": picture_styles.READY}

    def checked(values: dict, for_story: bool) -> dict:
        out = check_changes(values, for_story)
        look = out.get("interface.theme", "")
        if look.startswith("own-") and all(s["id"] != look for s in store.styles()):
            raise Invalid("That style no longer exists.")
        return out

    @app.post("/api/styles", status_code=201)
    async def add_style(body: dict):
        id_ = store.save_style(styles.check(body))
        return {"id": id_, "own": store.styles()}

    @app.put("/api/styles/{style_id}")
    async def change_style(style_id: str, body: dict):
        store.save_style(styles.check(body), style_id)
        return {"id": style_id, "own": store.styles()}

    @app.delete("/api/styles/{style_id}")
    async def delete_style(style_id: str):
        store.delete_style(style_id)
        return {"values": store.get_settings(), "own": store.styles()}

    @app.patch("/api/settings")
    async def change_settings(body: SettingsBody):
        store.change_settings(checked(body.values, for_story=False), body.reset)
        if "models.ollama" in (*body.values, *body.reset):
            await own_ollama.settle()
        queue.wake()
        return store.get_settings()

    @app.patch("/api/stories/{story_id}/settings")
    async def change_story_settings(story_id: str, body: SettingsBody):
        if any(not key.startswith(("interface.", "images.style", "writing.auto_options", "writing.choices")) for key in (*body.values, *body.reset)):  # looks can change while the narrator writes
            generator.require_idle(story_id)
        store.change_settings(checked(body.values, for_story=True), body.reset, story_id)
        return view(store.get_story(story_id))

    # --- images ---

    @app.get("/api/image-maker")
    async def image_maker():
        """What is installed for pictures. Doesn't start Forge."""
        return await queue.lists()

    @app.post("/api/image-maker/start")
    async def start_image_maker():
        await host.ready(roles.values(), lambda: False)
        return await queue.lists()

    @app.get("/api/stories/{story_id}/images")
    async def list_images(story_id: str):
        return [queue.view(i) for i in queue.of_story(story_id)]

    @app.post("/api/stories/{story_id}/images", status_code=201)
    async def add_image(story_id: str, body: ImageBody):
        return queue.view(queue.add(story_id, body.kind, body.turn_id, body.subject, body.prompt, {"style_id": body.style, "framing": body.framing, "right_now": body.right_now, "same_face": body.same_face, "like": body.like}))

    @app.post("/api/stories/{story_id}/images/prompt")
    async def suggest_prompt(story_id: str, body: ImageBody):
        return {"prompt": await write_prompt(roles, store.get_story(story_id), {**body.model_dump(), **({"params": {"people": people}} if (people := queue.people_of(story_id, body.like)) else {})})}

    @app.get("/api/images/{image_id}/file")
    async def image_file(image_id: str):
        image = store.get_image(image_id)
        file = queue.path(image_id, image["media"])
        if image["status"] != "done" or not file.is_file():
            raise NotFound("That image isn't there.")
        return FileResponse(file, media_type="video/mp4" if image["media"] == "video" else "image/png", headers={"Cache-Control": "max-age=31536000"})

    @app.post("/api/stories/{story_id}/images/{image_id}/keep-for-world")
    async def keep_for_world(story_id: str, image_id: str):
        """What someone looks like in this story becomes the picture of their card in the world."""
        story, image = store.get_story(story_id), store.get_image(image_id)
        record = (story["state"].get(f"{image['kind']}s") or {}).get(image["subject"]) or {}
        if image["story_id"] != story_id or image["media"] != "picture" or image["status"] != "done" or not story["world_id"] or not record.get("world_card"):
            raise Invalid("Only a finished picture of someone or somewhere with a card in the world can go there.")
        queue.keep_for_world(story["world_id"], record["world_card"], queue.path(image_id).read_bytes(), image["prompt"] or "")
        return [queue.view(i) for i in queue.of_story(story_id)]

    @app.post("/api/stories/{story_id}/images/{image_id}/use")
    async def use_image(story_id: str, image_id: str, body: UseBody):
        """Any finished picture of the story becomes a portrait or a background."""
        if body.kind == "location":
            generator.require_idle(story_id)  # the place itself may change with it
        queue.use(story_id, image_id, body.kind, body.subject)
        return [queue.view(i) for i in queue.of_story(story_id)]

    @app.post("/api/images/{image_id}/pick")
    async def pick_image(image_id: str):
        queue.pick(image_id)
        return {"ok": True}

    @app.post("/api/images/{image_id}/cancel")
    async def cancel_image(image_id: str):
        await queue.cancel(image_id)
        return {"ok": True}

    @app.post("/api/images/{image_id}/retry")
    async def retry_image(image_id: str):
        queue.retry(image_id)
        return {"ok": True}

    @app.delete("/api/images/{image_id}", status_code=204)
    async def delete_image(image_id: str):
        queue.delete(image_id)

    # --- videos ---

    @app.get("/api/video-maker")
    async def video_maker():
        """What is installed for videos. Doesn't start ComfyUI."""
        return await videos.lists()

    @app.post("/api/videos/sketch")
    async def sketch_video(body: VideoBody):
        """How large and how long a video with these settings gets."""
        return videos.sketch(body, None)

    @app.get("/api/stories/{story_id}/videos")
    async def list_videos(story_id: str):
        store.get_story(story_id)
        return [videos.view(v) for v in store.list_videos(story_id)]

    @app.post("/api/stories/{story_id}/videos", status_code=201)
    async def add_video(story_id: str, body: VideoBody):
        return videos.view(videos.add(story_id, body))

    @app.post("/api/stories/{story_id}/videos/sketch")
    async def sketch_story_video(story_id: str, body: VideoBody):
        return videos.sketch(body, story_id)

    @app.post("/api/stories/{story_id}/videos/prompt")
    async def suggest_video_prompt(story_id: str, body: VideoBody):
        return {"prompt": await videos.suggest(story_id, body)}

    @app.post("/api/videos/{video_id}/finish-now")
    async def finish_video_now(video_id: str):
        await videos.finish_now(video_id)
        return {"ok": True}

    # --- stories ---

    @app.get("/api/stories")
    async def list_stories():
        return store.list_stories()

    @app.post("/api/stories", status_code=201)
    async def create_story(body: NewStory):
        fields = body.model_dump()
        player = fields.pop("player")
        fields.pop("character"), fields.pop("library_id")
        about, truth = fields.pop("matter").strip(), fields.pop("truth").strip()
        world_id, start, state = fields.pop("world_id"), fields.pop("start"), None
        if world_id:
            home = store.atlas(world_id)
            world = World(rules_mode=body.rules_mode)
            world._atlas = home
            if start is not None:
                if not 0 <= start < len(home.starts):
                    raise Invalid("That opening no longer exists.")
                home.begin(world, home.starts[start])
                if " ".join(body.opening.split()) != " ".join(home.starts[start]["opening"].split()):
                    world.situations = []  # another opening has other facts; they are worked out before the first reply
            state = world.model_dump()
        begun = home.starts[start] if world_id and start is not None else {}
        if about and start is None:
            state = {**(state or {}), "situations": [Situation(id=new_id(), matter=about, truth=truth).model_dump()]}
        if not begun.get("time") and (minutes := time_told(body.opening)) is not None:
            state = {**(state or {}), "minutes": minutes}
        overrides = checked(fields.pop("settings"), for_story=True)
        if overrides.get("models.narrator") and not store.get_settings().get("models.narrator"):
            # The first model ever picked becomes the default for later stories.
            store.change_settings({"models.narrator": overrides["models.narrator"]})
        story_id = store.create_story(fields, player, overrides, world_id, state)
        if body.character:
            return await play_as(story_id, body.character, body.library_id)
        return view(store.get_story(story_id))

    @app.post("/api/stories/import", status_code=201)
    async def import_story(body: ImportFile):
        data = body.model_dump()
        if str(look := data["settings"].get("interface.theme", "")).startswith("own-") and all(s["id"] != look for s in store.styles()):
            del data["settings"]["interface.theme"]  # a style from another PC
        data["settings"] = checked(data["settings"], for_story=True)
        return view(store.get_story(store.import_story(data)))

    opened: dict[str, str] = {}  # stories that have only their opening, and what it said when the options were prepared

    @app.get("/api/stories/{story_id}")
    async def get_story(story_id: str):
        story = store.get_story(story_id)
        if [t["kind"] for t in story["turns"]] == ["opening"] and opened.get(story_id) != story["turns"][0]["text"]:
            opened[story_id] = story["turns"][0]["text"]  # once: a question that failed isn't asked again with every look
            await prepare(story_id)
        generator.resume_cards(story_id)  # any left over from the last time the app ran
        return view(story)

    @app.patch("/api/stories/{story_id}")
    async def update_story(story_id: str, body: StoryPatch):
        generator.require_idle(story_id)
        changes = body.model_dump(exclude_unset=True)
        player = changes.pop("player", None)
        return view(store.update_story(story_id, changes, player))

    @app.delete("/api/stories/{story_id}", status_code=204)
    async def delete_story(story_id: str):
        generator.require_idle(story_id)
        await cards.pause(story_id)
        await queue.stop_story(story_id)
        store.bin_story(story_id)

    @app.post("/api/stories/{story_id}/copy", status_code=201)
    async def copy_story(story_id: str, body: CopyBody):
        generator.require_idle(story_id)
        title = store.get_story(story_id)["title"]
        new, files = await asyncio.to_thread(store.copy_story, story_id, f"{title[:180]}, another path", body.until)
        await asyncio.to_thread(queue.copy_files, files)
        return {"id": new}

    @app.get("/api/stories/{story_id}/export")
    async def export_story(story_id: str):
        return JSONResponse(
            store.export_story(story_id),
            headers={"Content-Disposition": f'attachment; filename="story-{story_id[:8]}.json"'},
        )

    @app.get("/api/stories/{story_id}/so-far")
    async def so_far(story_id: str):
        return retell.so_far(store.get_story(story_id), store.memories(story_id))

    def for_book(story_id: str):
        story = store.get_story(story_id)
        images = store.list_images(story_id)
        cover = next((s["cover"] for s in store.list_stories() if s["id"] == story_id), None)
        cover = queue.path(cover) if cover and queue.path(cover).is_file() else None
        return story, retell.pictures_of(story, images, queue.path), cover

    @app.get("/api/stories/{story_id}/book/size")
    def book_size(story_id: str):
        """Bytes of its pictures in the book; as text they take a third more."""
        _, pictures, cover = for_book(story_id)
        files = [p for some in pictures.values() for p in some] + ([cover] if cover else [])
        return {"pictures": len(files), "bytes": sum(p.stat().st_size for p in files) * 4 // 3}

    @app.get("/api/stories/{story_id}/book")
    def book(story_id: str, pictures: bool = True):
        story, found, cover = for_book(story_id)
        name = re.sub(r"[^A-Za-z0-9 _-]+", "", story["title"]).strip()[:80] or "story"
        return Response(retell.book(story, found if pictures else {}, cover if pictures else None), media_type="text/html; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.html"', "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'"})

    @app.post("/api/stories/{story_id}/generate")
    async def generate(story_id: str, body: Action):
        generation = await generator.start(story_id, body.action, body.text, body.uses or None, [x.model_dump() for x in body.lines] if body.action == "say" else None,
                                           body.reply_to.model_dump() if body.reply_to and body.action in ("do", "say") else None)

        async def lines():
            while (event := await generation.events.get()) is not None:
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(
            lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"}
        )

    async def prepare(story_id: str) -> None:
        await cards.pause(story_id)  # it comes before what is being done now
        generator.ahead.ask_ways(story_id)
        generator.resume_cards(story_id)

    @app.post("/api/stories/{story_id}/options")
    async def options(story_id: str, body: OptionsBody):
        """Choices for what to do next. The story stays as it is."""
        generator.require_idle(story_id)
        if not body.before and (ready := await generator.ahead.prepared(story_id)):
            return {"options": ready}
        generator.require_idle(story_id)  # the player may have gone on while this waited
        await cards.pause(story_id)
        try:
            story = store.get_story(story_id)
            found = await ways.suggest(store, roles, story_id, body.before)
            if roles.values(story_id)["writing.auto_options"]:
                generator.ahead.keep_ways(story, found["options"], body.more)
            return found
        finally:
            generator.resume_cards(story_id)

    @app.get("/api/stories/{story_id}/options")
    async def options_coming(story_id: str):
        """Are choices being prepared? Asked every second, so it reads nothing."""
        return {"making": generator.ahead.wants_ways(story_id)}

    @app.post("/api/stories/{story_id}/options/prepare")
    async def prepare_options(story_id: str):
        """The player has just asked to have them after every reply: also after the one that stands there."""
        if not generator.is_running(story_id):
            await prepare(story_id)
        return {"making": generator.ahead.wants_ways(story_id)}

    # --- what is remembered of earlier parts ---

    @app.get("/api/stories/{story_id}/memory")
    async def memories(story_id: str):
        story = store.get_story(story_id)
        return memory.listed(story, store.memories(story_id), last_first(memory.told(story["turns"])))

    @app.put("/api/stories/{story_id}/memory/{key}")
    async def change_memory(story_id: str, key: str, body: MemoryBody):
        """Your own words for an earlier part, or without any: have it written again."""
        if key not in store.memories(story_id):
            raise NotFound("That summary no longer exists.")
        if body.text.strip():
            store.save_memory(story_id, key, body.text.strip(), edited=True)
        else:
            await cards.pause(story_id)
            store.forget_memory(story_id, key)
            generator.resume_cards(story_id)
        return await memories(story_id)

    def collecting(story_id: str) -> dict | None:
        job = cards.memory.collecting.get(story_id)
        return job and {"done": job["done"], "parts": job["parts"], "found": job["found"], "error": job["error"], "over": bool(job.get("over"))}

    @app.get("/api/stories/{story_id}/facts/collect")
    async def collect_state(story_id: str):
        return collecting(story_id)

    @app.post("/api/stories/{story_id}/facts/collect")
    async def collect_facts(story_id: str):
        """Goes through the story so far for lasting facts, while nothing else is going on."""
        story = store.get_story(story_id)
        cards.memory.collect_from(story)
        generator.resume_cards(story_id)
        return collecting(story_id)

    @app.delete("/api/stories/{story_id}/facts/collect")
    async def stop_collecting(story_id: str):
        cards.memory.collecting.pop(story_id, None)
        return None

    @app.put("/api/stories/{story_id}/facts/{key}")
    async def change_fact(story_id: str, key: str, body: FactBody):
        """The player's own words count, and undo leaves them alone. `key` is `new` for a new one."""
        _, world = load_world(story_id)
        if key != "new" and key not in world.facts:
            raise NotFound("That fact no longer exists.")
        old = world.facts.get(key) or Fact(text="", at=world.now, own=True, known_by=awake_here(world))
        given = body.model_dump(exclude_unset=True)
        if not (given.get("text", old.text) or "").strip():
            raise Invalid("Write what is to be remembered.")
        fact = Fact(**{**old.model_dump(), **given})
        if fact.kind in TO_SETTLE and fact.state == "true":
            fact.state = "open"
        elif fact.kind not in TO_SETTLE and fact.state == "open":
            fact.state = "true"
        fact.ended = None if fact.live else fact.ended if fact.ended is not None else world.now
        fact.replaced_by = "" if fact.live else fact.replaced_by
        fact.edited = old.edited or any(getattr(fact, f) != getattr(old, f) for f in ("kind", "text", "who", "where", "reason", "other_words", "known_by"))
        world.facts[new_id() if key == "new" else key] = fact
        return save_world(story_id, world)

    @app.delete("/api/stories/{story_id}/facts/{key}")
    async def forget_fact(story_id: str, key: str):
        _, world = load_world(story_id)
        if not world.facts.pop(key, None):
            raise NotFound("That fact no longer exists.")
        return save_world(story_id, world)

    # --- world and sheets ---

    def load_world(story_id: str) -> tuple[dict, World]:
        generator.require_idle(story_id)
        story = store.get_story(story_id)
        return story, world_of(story)

    def save_world(story_id: str, world: World) -> dict:
        cards.finish(story_id, world)
        store.save_state(story_id, world.model_dump())
        return view(store.get_story(story_id))

    @app.patch("/api/stories/{story_id}/state")
    async def edit_state(story_id: str, changes: dict[str, Any]):
        """Replace whole parts of the world, such as `inventory` or `sheet`."""
        story, world = load_world(story_id)
        before = world
        world = World(**{**before.model_dump(), **changes, "rules_mode": story["rules_mode"]})
        world._atlas, world._house = before._atlas, before._house
        world.rename(before)
        for key, person in world.characters.items():
            if person != (old := before.characters.get(key)):
                person.edited = True
                fields = ("name", "race", "sex", "age", "role", "about", "looks", "usual_clothes", "personality", "speech", "goals", "ties")  # not what they wear now: that goes on with the story
                if person.looks != (old.looks if old else ""):
                    person.clothes_apart = "" if restrictions.GARMENT.search(person.looks) else "yes"
                person.own = list(dict.fromkeys([*person.own, *(f for f in fields if getattr(person, f) != getattr(old or Person(name=""), f))]))
        if world.player.looks != before.player.looks:
            world.player.clothes_apart = "" if restrictions.GARMENT.search(world.player.looks) else "yes"
        if built(world):
            engine(world).refresh(world.current_sheet, world.inventory)
        if world.current_sheet.hp > 0 and world.rules_mode != "none":  # there, bringing someone back is a change of its own
            world.dead = False
        return save_world(story_id, world)

    @app.post("/api/stories/{story_id}/matter/{key}")
    async def work_out_facts(story_id: str, key: str):
        """Settle anew what is really going on. `key` is a quest or "situation"."""
        generator.require_idle(story_id)
        await cards.pause(story_id)  # the player waits for this one
        try:
            await cards.work_out(story_id, key)
        finally:
            generator.resume_cards(story_id)
        return view(store.get_story(story_id))

    @app.put("/api/stories/{story_id}/matter/{key}")
    async def write_facts(story_id: str, key: str, body: FactsBody):
        generator.require_idle(story_id)
        await cards.pause(story_id)
        cards.write_facts(story_id, key, body.matter, body.truth)
        return view(store.get_story(story_id))

    def existing(world: World, *keys: str) -> None:
        if any(k not in world.characters for k in keys):
            raise NotFound("That character no longer exists.")

    @app.post("/api/stories/{story_id}/characters/{key}/write")
    async def write_card(story_id: str, key: str):
        """Fill in what is still empty on a card, in the background."""
        _, world = load_world(story_id)
        existing(world, key)
        await cards.pause(story_id)
        cards.ask_again(story_id, key)
        world.characters[key].card = "pending"
        save_world(story_id, world)
        generator.resume_cards(story_id)
        return view(store.get_story(story_id))

    @app.post("/api/stories/{story_id}/characters/{key}/parts/{part}")
    async def rewrite_part(story_id: str, key: str, part: CardPart):
        """Write one part of a card again. `key` is `player` for the player's own. The old text is kept."""
        load_world(story_id)
        await cards.pause(story_id)  # the player waits for this one
        try:
            await cards.rewrite(story_id, key, part)
        finally:
            generator.resume_cards(story_id)
        return view(store.get_story(story_id))

    @app.delete("/api/stories/{story_id}/characters/{key}/parts/{part}")
    async def put_part_back(story_id: str, key: str, part: CardPart):
        """The text from before it was last written again."""
        _, world = load_world(story_id)
        if not card_of(world, key).earlier.get(part):
            raise Invalid("There is no earlier text to put back.")
        cards.put_back(story_id, key, part)
        return view(store.get_story(story_id))

    @app.post("/api/stories/{story_id}/characters/{key}/split")
    async def split_clothes(story_id: str, key: str):
        """Take the clothes out of the looks, also where the player wrote them. `key` is `player` for the player's own."""
        _, world = load_world(story_id)
        if not card_of(world, key).looks:
            raise Invalid("There is nothing under Looks to split.")
        await cards.pause(story_id)  # the player waits for this one
        try:
            await cards.split(story_id, key)
        finally:
            generator.resume_cards(story_id)
        if card_of(load_world(story_id)[1], key).clothes_apart != "yes":
            raise Invalid("The helper model couldn't split this text without losing words, so it stays as it was. You can move the clothes by hand under “Edit card”.")
        return view(store.get_story(story_id))

    @app.post("/api/stories/{story_id}/characters/{key}/merge")
    async def merge_cards(story_id: str, key: str, other: str):
        """`other` is the same person as `key` and goes away."""
        _, world = load_world(story_id)
        existing(world, key, other)
        if key == other:
            raise Invalid("Pick a different card to merge.")
        await cards.pause(story_id)
        world.merge(key, other)
        world.characters[key].edited = True
        save_world(story_id, world)
        generator.resume_cards(story_id)
        return view(store.get_story(story_id))

    @app.post("/api/stories/{story_id}/roll")
    async def roll(story_id: str, body: RollBody):
        """A roll by hand. The next action uses its result."""
        story, world = load_world(story_id)
        if world.rules_mode == "none":
            raise Invalid("There are no dice in a story without a game system.")
        if built(world):
            roll = {"kind": "turn", "plan": {"uses": [{"id": "check", "skill": referee.skill_name(referee.view(world, story["player"]["name"]), body.skill),
                                                       "dc": engine(world).difficulty(body.difficulty, world.current_sheet.level), "edge": body.edge}], "foes": []}}
            engine(world).play(world.model_copy(deep=True), story["player"]["name"], roll, rng=dice)  # the dice are kept; it counts with the next action
            world.pending_roll = roll
            return save_world(story_id, world)
        world.pending_roll = game.rules[world.rules_mode].roll(
            world.current_sheet, Judgement(needs_roll=True, **body.model_dump(), in_fight=world.fight_round > 0)
        )
        return save_world(story_id, world)

    @app.post("/api/stories/{story_id}/rest")
    async def rest(story_id: str, body: RestBody):
        story, world = load_world(story_id)
        if world.dead or world.current_sheet.hp == 0:
            raise Invalid("Your character is in no state to rest.")
        if world.fight_round:
            raise Invalid("You can't rest in the middle of a fight.")
        night = 480
        if built(world):
            night = engine(world).night(world)
            engine(world).rest(world, story["player"]["name"], body.kind, body.dice)
        else:
            game.rules[world.rules_mode].rest(world.current_sheet, body.kind)
        if body.kind == "short":
            for person in party.members(world, here=True).values():
                if stats := world.stats_of(person):
                    stats.hp = min(stats.max_hp, stats.hp + max(1, stats.max_hp // 2))
            world.follow_rules_mode()
        if body.kind == "long":  # a night heals everyone still alive
            for person in world.characters.values():
                if person.alive and (stats := world.stats_of(person)):
                    stats.hp, stats.temp_hp, stats.used = stats.max_hp, 0, {}
            world.follow_rules_mode()
        world.pass_time(night if body.kind == "long" else 60)
        if built(world):
            engine(world).after_story(world)
        return save_world(story_id, world)

    def rules_of(mode: str):
        if mode not in ENGINES:
            raise NotFound("There are no such rules.")
        return ENGINES[mode], DRAFTS[mode]

    def draft_of(mode: str, body: DraftBody):
        """The draft as these rules know it."""
        drafts = rules_of(mode)[1]
        try:
            return drafts.Draft(sheet=body.sheet, gear=body.gear, items=body.items)
        except ValidationError as exc:
            raise Invalid("This character is damaged or was made with other rules.") from exc

    @app.get("/api/rules/{mode}")
    def rules_info(mode: str):
        """What a character can be, and where these rules come from."""
        pack = rules_of(mode)[0].load()
        short = lambda group: [{"id": k, "name": v["name"], "text": v.get("text", ""), "rare": v.get("rarity") or ""} for k, v in group.items()]  # noqa: E731
        if mode == "opend6":
            return {"classes": short(pack.careers), "species": short(pack.species), "backgrounds": [], "credit": pack.info["credit"], "narrated": ENGINES[mode].narrated(pack)}
        if mode == "cwn":
            return {"classes": short(pack.types), "species": [], "backgrounds": short(pack.backgrounds), "credit": pack.info["credit"], "narrated": ENGINES[mode].narrated(pack)}
        people = {"ancestries": short(pack.ancestries)} if mode == "pf2e" else {"species": short(pack.species)}
        return {"classes": short(pack.classes), **people, "backgrounds": short(pack.backgrounds), "credit": pack.info["credit"], "narrated": ENGINES[mode].narrated(pack)}

    @app.post("/api/stories/{story_id}/character")
    async def build_character(story_id: str, body: BuildBody):
        """Quick build: a finished character by the rules of the story, in place of the current sheet."""
        _, world = load_world(story_id)
        if world.rules_mode not in ENGINES:
            raise Invalid("Characters of these rules aren't built by the app.")
        drafts = DRAFTS[world.rules_mode]
        sheet, items, gold = drafts.finish_new(drafts.quick(**{k: v for k, v in body.model_dump().items() if v and k in drafts.Sheet.model_fields}))
        setattr(world.sheet, world.rules_mode, sheet)
        world.inventory |= items
        world.money += gold
        world.fight, world.fight_round, world.foe, world.dead, world.pending_roll = {}, 0, "", False, None
        return save_world(story_id, world)

    # --- making, changing, levelling and keeping characters ---

    creators: dict[str, bytes] = {}

    @app.get("/api/rules/{mode}/creator")
    def creator(mode: str):
        drafts = rules_of(mode)[1]
        if mode not in creators:
            creators[mode] = json.dumps(drafts.creator(), ensure_ascii=False).encode()
        return Response(creators[mode], media_type="application/json")

    @app.get("/api/rules/{mode}/dice")
    async def ability_dice(mode: str):
        """Six ability scores: four dice each, without the lowest. In Cities Without Number three dice, and the worst score becomes 14."""
        if mode == "cwn":
            scores = sorted((sum(luck.randint(1, 6) for _ in range(3)) for _ in range(6)), reverse=True)
            return {"rolls": [], "scores": sorted([*scores[:5], max(14, scores[5])], reverse=True)}
        rolls = [sorted((luck.randint(1, 6) for _ in range(4)), reverse=True) for _ in range(6)]
        return {"rolls": rolls, "scores": sorted((sum(r[:3]) for r in rolls), reverse=True)}

    @app.post("/api/rules/{mode}/draft")
    def draft(mode: str, body: DraftBody):
        before = draft_of(mode, body.model_copy(update={"sheet": body.before})).sheet if body.before else None
        return rules_of(mode)[1].look(draft_of(mode, body), pick=body.pick, before=before, anything=body.anything)

    @app.post("/api/rules/{mode}/finish")
    def finish(mode: str, body: DraftBody):
        """The draft as a character that can be saved or played."""
        sheet, items, gold = rules_of(mode)[1].finish_new(draft_of(mode, body))
        return {"sheet": sheet, "inventory": items, "money": gold}

    async def play_as(story_id: str, character: library.Saved, library_id: str) -> dict:
        _, world = load_world(story_id)
        library.put_in(world, character, library_id)
        store.update_story(story_id, {}, {"name": character.name, "description": character.description})
        done = save_world(story_id, world)
        await queue.release(story_id, "player")
        if library_id and portrait(library_id).is_file():
            queue.adopt(story_id, "player", portrait(library_id))
        else:
            queue.picture_new_character(story_id, "player")
        return done

    @app.put("/api/stories/{story_id}/player")
    async def replace_player(story_id: str, body: PlayBody):
        """The player goes on as this character, in place of the current one."""
        return await play_as(story_id, body.character, body.library_id)

    @app.put("/api/stories/{story_id}/built-sheet")
    async def change_built_sheet(story_id: str, sheet: dict):
        """The character as edited in the character editor; wounds and spent uses stay."""
        _, world = load_world(story_id)
        if not built(world) or world.fight:
            raise Invalid("The character can't be changed right now." if world.fight else "This character isn't made by the rules yet.")
        before = world.model_dump()
        new = draft_of(world.rules_mode, DraftBody(sheet=sheet)).sheet
        setattr(world.sheet, world.rules_mode, DRAFTS[world.rules_mode].change_sheet(world.current_sheet, new, world.inventory))
        return save_own(story_id, world, library.own_line("Changed the character", before, world))

    @app.get("/api/stories/{story_id}/improve")
    async def improvements(story_id: str, teacher: bool = False):
        """What every skill costs to improve, for rules without levels."""
        sheet = World(**store.get_story(story_id)["state"]).sheet.opend6
        return {"points": sheet.character_points, "marks": sheet.dark_marks, "list": DRAFTS["opend6"].prices(sheet, teacher)}

    @app.post("/api/stories/{story_id}/improve")
    async def improve(story_id: str, body: ImproveBody):
        _, world = load_world(story_id)
        if world.rules_mode != "opend6":
            raise Invalid("These rules have levels instead.")
        if world.fight or world.dead:
            raise Invalid("Not in the middle of a fight." if world.fight else "The character is dead.")
        before = world.model_dump()
        try:
            world.sheet.opend6 = DRAFTS["opend6"].improve(world.sheet.opend6, body.picked, world.inventory, body.teacher, body.anything)
        except ValueError as exc:
            raise Invalid(str(exc)) from exc
        return save_own(story_id, world, library.own_line("Improved the character", before, world))

    @app.post("/api/stories/{story_id}/level-up")
    async def level_up(story_id: str, body: LevelBody):
        _, world = load_world(story_id)
        if world.fight or world.dead:
            raise Invalid("Not in the middle of a fight." if world.fight else "The character is dead.")
        return save_own(story_id, world, library.level_up(world, body.choices, body.skills, body.roll_hp, body.anything, luck))

    def save_own(story_id: str, world: World, line: dict) -> dict:
        """Saves what the player did between turns and writes it into the history of the last one."""
        story = store.get_story(story_id)
        cards.finish(story_id, world)
        meta = None
        if story["turns"] and line["edits"]:
            turn = story["turns"][-1]
            meta = turn["versions"][turn["active_version"]]["meta"] or {}
            meta = {**meta, "changes": [*meta.get("changes", []), line]}
        store.save_state(story_id, world.model_dump(), meta)
        return view(store.get_story(story_id))

    def portrait(library_id: str):
        return config.db_path.parent / "images" / f"library-{library_id}.png"

    def entry(row: dict) -> dict:
        file = portrait(row["id"])
        return {"id": row["id"], "updated_at": row["updated_at"], "character": row["data"], "picture": int(file.stat().st_mtime) if file.is_file() else 0}

    @app.get("/api/characters")
    async def list_characters():
        return [entry(r) for r in store.library()]

    @app.post("/api/characters", status_code=201)
    async def add_character(body: library.Saved):
        return entry(store.library_get(store.library_save(body.model_dump())))

    @app.post("/api/characters/import", status_code=201)
    async def import_character(body: CharacterFile):
        picture = read_picture(decoded(body.picture)) if body.picture else None
        id_ = store.library_save(body.character.model_dump())
        if picture:
            write_portrait(id_, picture)
        return entry(store.library_get(id_))

    @app.get("/api/characters/{character_id}")
    async def get_character(character_id: str):
        return entry(store.library_get(character_id))

    @app.put("/api/characters/{character_id}")
    async def change_character(character_id: str, body: library.Saved):
        store.library_get(character_id)
        return entry(store.library_get(store.library_save(body.model_dump(), character_id)))

    @app.delete("/api/characters/{character_id}", status_code=204)
    async def delete_character(character_id: str):
        store.library_delete(character_id)
        portrait(character_id).unlink(missing_ok=True)

    @app.post("/api/characters/{character_id}/copy", status_code=201)
    async def copy_character(character_id: str):
        data = store.library_get(character_id)["data"]
        made = store.library_save({**data, "name": f"{data['name'][:190]} (copy)"})
        if portrait(character_id).is_file():
            write_portrait(made, portrait(character_id).read_bytes())
        return entry(store.library_get(made))

    @app.get("/api/characters/{character_id}/export")
    async def export_character(character_id: str):
        data = store.library_get(character_id)["data"]
        file = portrait(character_id)
        body = {"format": library.FORMAT, "version": library.VERSION, "character": data, "picture": base64.b64encode(file.read_bytes()).decode() if file.is_file() else ""}
        name = "".join(c if c.isascii() and c.isalnum() else "-" for c in data["name"]).strip("-") or "character"
        return JSONResponse(body, headers={"Content-Disposition": f'attachment; filename="{name}.character.json"'})

    @app.get("/api/characters/{character_id}/picture")
    async def character_picture(character_id: str):
        store.library_get(character_id)
        if not portrait(character_id).is_file():
            raise NotFound("There is no picture of this character.")
        return FileResponse(portrait(character_id), media_type="image/png")

    @app.put("/api/characters/{character_id}/picture")
    async def set_character_picture(character_id: str, request: Request):
        """The body is the picture itself; an empty one removes it."""
        store.library_get(character_id)
        data = await request.body()
        if data:
            write_portrait(character_id, read_picture(data))
        else:
            portrait(character_id).unlink(missing_ok=True)
        return entry(store.library_get(character_id))

    def keep_first_portrait(story_id: str, file) -> None:
        """A character saved without a portrait gets the first one a story makes, so the next story has it too."""
        id_ = world_of(store.get_story(story_id)).library_id
        if id_ and any(r["id"] == id_ for r in store.library()) and not portrait(id_).is_file():
            write_portrait(id_, file.read_bytes())

    queue.on_player = keep_first_portrait

    def write_portrait(character_id: str, data: bytes) -> None:
        portrait(character_id).parent.mkdir(parents=True, exist_ok=True)
        portrait(character_id).write_bytes(data)

    @app.post("/api/stories/{story_id}/save-character")
    async def save_character(story_id: str, body: SaveBody):
        """Keeps the player's character, as they are now, in the library."""
        story, world = load_world(story_id)
        world.library_id = store.library_save(library.of_story(story).model_dump(), body.replace)
        if picture := queue.newest(story_id, "player"):
            write_portrait(world.library_id, picture.read_bytes())
        return save_world(story_id, world)

    @app.post("/api/stories/{story_id}/companions")
    async def add_companion(story_id: str, body: PlayBody):
        """Someone from the library travels along from now on."""
        _, world = load_world(story_id)
        if any(p.name.casefold() == body.character.name.casefold() for p in world.characters.values()):
            raise Invalid(f"There is already a card for {body.character.name} in this story.")
        if len(party.members(world)) >= roles.values(story_id)["party.size"]:
            raise Invalid("Your party is full. The limit is in the settings, under Party.")
        key = library.as_companion(world, body.character)
        done = save_world(story_id, world)
        if body.library_id and portrait(body.library_id).is_file():
            queue.adopt(story_id, key, portrait(body.library_id))
        else:
            queue.picture_new_character(story_id, key)
        return done

    @app.post("/api/stories/{story_id}/party/{key}")
    async def change_party(story_id: str, key: str, body: PartyBody):
        """Take someone into the party, let them go, or give them a standing order."""
        story, world = load_world(story_id)
        existing(world, key)
        before, person = world.model_dump(), world.characters[key]
        if body.action == "order":
            if not person.companion:
                raise Invalid(f"{person.name} isn't in your party.")
            person.order = body.order
            return save_world(story_id, world)
        if body.action == "join":
            if not person.alive or person.companion:
                raise Invalid(f"{person.name} can't join your party.")
            if len(party.members(world)) >= roles.values(story_id)["party.size"]:
                raise Invalid("Your party is full. The limit is in the settings, under Party.")
            if any(f.get("person") == key for f in world.fight.get("foes", [])) or world.foe == key:
                raise Invalid(f"You are fighting {person.name} right now.")
            party.join(person)
        else:
            party.leave(person)
            person.loyalty = None
        line = library.own_line(f"{person.name} joined your party" if body.action == "join" else f"You let {person.name} go", before, world, key)
        if person.card == "pending":
            cards.ask_again(story_id, key)
        done = save_own(story_id, world, line)
        generator.resume_cards(story_id)
        return done

    @app.get("/api/stories/{story_id}/party")
    async def party_options(story_id: str):
        """What each member could do right now, for commanding them move by move."""
        story = store.get_story(story_id)
        world = world_of(story)
        if built(world):
            members, _, _ = engine(world).scene(world, story["player"]["name"])
            return {m["id"]: m["options"] for m in members}
        return {} if world.rules_mode == "none" else {k: SIMPLE_MOVES for k in party.members(world, here=True)}

    @app.get("/api/stories/{story_id}/actions")
    async def actions(story_id: str):
        """Everything the character can do right now, for the actions window. Empty unless built by the rules."""
        story = store.get_story(story_id)
        world = world_of(story)
        return referee.view(world, story["player"]["name"]) if built(world) else None

    @app.get("/api/stories/{story_id}/converted-sheet")
    async def converted_sheet(story_id: str, to: Mode):
        return sheet_under(store.get_story(story_id)["state"], to)

    @app.post("/api/stories/{story_id}/suggest-sheet")
    async def suggest(story_id: str, to: Mode | None = None):
        """Made from the character's card. `to`: for rules the story doesn't have yet."""
        story, world = load_world(story_id)
        return await suggest_sheet(roles, game.rules[to or world.rules_mode], story)

    @app.post("/api/stories/{story_id}/stop")
    async def stop(story_id: str):
        return {"stopped": await generator.stop(story_id)}

    @app.post("/api/stories/{story_id}/undo")
    async def undo(story_id: str):
        generator.require_idle(story_id)
        await cards.pause(story_id)
        before = store.get_story(story_id)["state"]
        story = store.undo(story_id)
        state = keep_edited(before, story["state"])
        if state is not story["state"]:
            store.save_state(story_id, state)
            story = store.get_story(story_id)
        await prepare(story_id)
        return view(story)

    @app.post("/api/stories/{story_id}/redo")
    async def redo(story_id: str):
        generator.require_idle(story_id)
        return view(store.redo(story_id))

    @app.put("/api/stories/{story_id}/turns/{turn_id}")
    async def edit_turn(story_id: str, turn_id: int, body: TextBody):
        generator.require_idle(story_id)
        old = next((t["text"] for t in store.get_story(story_id)["turns"] if t["id"] == turn_id and t["kind"] == "opening"), "")
        after = store.edit_turn(story_id, turn_id, body.text)
        if len(memory.words(old) - memory.words(body.text)) + len(memory.words(body.text) - memory.words(old)) > 3 and old and all(t["kind"] != "narrator" for t in after["turns"]):
            await cards.pause(story_id)
            facts = {k: f for k, f in (after["state"].get("facts") or {}).items() if f["kind"] != "private" or f["source"] or f["own"] or f["edited"]}
            store.save_state(story_id, {**after["state"], "situations": [], "facts": facts})  # another opening has other facts, and other secrets
            cards.forget_facts(story_id)
            generator.resume_cards(story_id)
            after = store.get_story(story_id)
        if after["turns"][-1]["id"] == turn_id:
            await prepare(story_id)
        return view(after)

    @app.get("/api/stories/{story_id}/turns/{turn_id}/calls")
    async def turn_calls(story_id: str, turn_id: int):
        """Everything sent to the text model for this reply, word for word, with the raw answers."""
        made = [calls.shown(c) for c in store.calls(story_id, turn_id)]
        if made:
            return {"calls": made, "why": ""}
        replies = [t["id"] for t in store.get_story(story_id)["turns"] if t["kind"] == "narrator"]
        keep = roles.values()["interface.keep_prompts"]
        old = turn_id in replies and keep not in ("all", "none") and len(replies) - replies.index(turn_id) > int(keep)
        return {"calls": [], "why": "It is no longer kept for replies this old. The settings say for how many it is kept." if old
                else "Nothing is kept, because the settings say so." if keep == "none" else "It wasn't recorded for this reply."}

    @app.post("/api/stories/{story_id}/turns/{turn_id}/changes/{index}/toggle")
    async def toggle_change(story_id: str, turn_id: int, index: int):
        """Undo one recorded change, or restore it."""
        generator.require_idle(story_id)
        await cards.pause(story_id)
        try:
            return view(store.toggle_change(story_id, turn_id, index))
        finally:
            generator.resume_cards(story_id)

    @app.put("/api/stories/{story_id}/turns/{turn_id}/version")
    async def select_version(story_id: str, turn_id: int, body: VersionBody):
        generator.require_idle(story_id)
        await cards.pause(story_id)
        store.select_version(story_id, turn_id, body.index)
        await prepare(story_id)
        return view(store.get_story(story_id))

    if config.dist_dir.is_dir():
        app.mount("/", Pages(directory=config.dist_dir, html=True), name="frontend")
    return app
