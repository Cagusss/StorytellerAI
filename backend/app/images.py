"""Makes pictures in the background: a saved queue, a small image-maker interface, and Forge Neo behind it."""
import asyncio
import base64
import json
import logging
import os
import random
import re
import shutil
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import picture_styles, restrictions
from .config import ROOT, Config
from .generation import Generator
from .cards import NAME_FILLER, mentions, setting, whole_sentences
from .clothes import bodily
from .parts import Places
from .llm import LLMClient, LLMError
from .roles import Roles
from .rules import ask_for_everything
from .settings import Values
from .store import Invalid, NotFound, Store
from .who import descriptive, guess, in_words, outline
from .world import Person, plain

sys.path.insert(0, str(ROOT))
import image_server  # noqa: E402  (the launcher in the project folder, shared with start-images.bat)

log = logging.getLogger("storyteller.images")

SMALL = 2_000_000_000  # bytes Forge may keep on the graphics card without its models


class ImageError(Exception):
    pass


# --- choosing settings that suit the image model ---


@dataclass(frozen=True)
class Family:
    """What a kind of image model needs. `modules` are patterns, matched against the installed files."""

    pattern: str
    sampler: str
    scheduler: str
    steps: int
    cfg: float
    modules: tuple[str, ...] = ()


FAMILIES = (
    Family(r"krea", "Euler", "Simple", 8, 1.0, (r"qwen_image_vae", r"qwen3vl_4b")),
    Family(r"z.?image", "Euler", "Simple", 8, 1.0, (r"^ae\b", r"qwen_3_4b")),
    Family(r"klein", "Euler", "Simple", 4, 1.0, (r"flux2-vae", r"qwen_3_4b")),
    Family(r"qwen.?image", "Euler", "Simple", 8, 2.5, (r"qwen_image_2\.1_vae", r"qwen3vl_8b")),
    Family(r"lightning|turbo|hyper|lcm", "Euler a", "SGM Uniform", 6, 1.0),
    Family(r"", "Euler a", "Automatic", 24, 6.0),
)


def family_of(checkpoint: str) -> Family:
    return next(f for f in FAMILIES if re.search(f.pattern, checkpoint, re.IGNORECASE))


def auto_checkpoint(names: list[str], mode: str) -> str | None:
    """A fast installed model. On the processor the small SDXL kind is far quicker than the newer big ones."""
    usable = [n for n in names if not re.search(r"video|wan|edit", n, re.IGNORECASE)]
    fast = [n for n in usable if re.search(r"lightning|turbo|hyper|lcm|klein", n, re.IGNORECASE)]
    small = [n for n in fast if re.search(r"xl|sd15|sd1\.5", n, re.IGNORECASE)]
    order = (small, fast, usable) if mode == "cpu" else (fast, usable)
    return next((group[0] for group in order if group), None)


def auto_modules(family: Family, modules: list[dict]) -> list[str]:
    found = []
    for pattern in family.modules:
        matches = [m for m in modules if re.search(pattern, m["name"], re.IGNORECASE)]
        if not matches:
            raise ImageError(f"No installed VAE or text encoder matches “{pattern}”. Choose them in the image settings.")
        # Prefer the compact version of a file: it needs half the memory.
        matches.sort(key=lambda m: not re.search(r"fp8|int8", m["name"], re.IGNORECASE))
        found.append(matches[0]["name"])
    return found


# --- the image maker ---


class ImageMaker(Protocol):
    async def is_up(self) -> bool: ...

    async def catalog(self) -> dict: ...

    async def tools(self) -> dict: ...

    async def draw(self, params: dict, portraits: list[bytes] = ()) -> bytes: ...

    async def progress(self) -> float: ...

    async def interrupt(self) -> None: ...

    async def unload(self) -> None: ...

    async def memory(self) -> tuple[int, int] | None: ...

    async def busy(self) -> bool: ...

    async def close(self) -> None: ...


class ForgeNeo:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self._side = random.randrange(912, 1025, 16)
        self._http = httpx.AsyncClient(
            base_url=url + "/sdapi/v1", transport=transport, timeout=httpx.Timeout(20, connect=3), trust_env=False
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def is_up(self) -> bool:
        try:
            return (await self._http.get("/samplers")).is_success
        except httpx.TransportError:
            return False

    async def catalog(self) -> dict:
        try:
            models, modules, samplers, schedulers = await asyncio.gather(
                *(self._http.get(p) for p in ("/sd-models", "/sd-modules", "/samplers", "/schedulers"))
            )
            return {
                # Forge adds " [hash]" to a title once the model was used; the name must stay the same.
                "checkpoints": [re.sub(r" \[[0-9a-f]+\]$", "", m["title"]) for m in models.json()],
                "modules": [{"name": m["model_name"], "file": m["filename"]} for m in modules.json()],
                "samplers": [s["name"] for s in samplers.json()],
                "schedulers": [s["label"] for s in schedulers.json()],
            }
        except (httpx.TransportError, ValueError, KeyError) as exc:
            raise ImageError(f"Forge Neo at {self.url} didn't answer as expected.") from exc

    async def tools(self) -> dict:
        """Which scripts and LoRAs it has, for pictures guided by portraits."""
        try:
            scripts, loras = (r.json() for r in await asyncio.gather(self._http.get("/scripts"), self._http.get("/loras")))
            return {"scripts": [s.lower() for s in scripts.get("txt2img") or []], "loras": [x["name"] for x in loras] if isinstance(loras, list) else []}
        except (httpx.TransportError, ValueError, KeyError, AttributeError):
            return {"scripts": [], "loras": []}

    async def draw(self, params: dict, portraits: list[bytes] = ()) -> bytes:
        files = {m["name"]: m["file"] for m in (await self.catalog())["modules"]}
        body = {
            "prompt": params["prompt"], "negative_prompt": params["negative"],
            "width": params["width"], "height": params["height"], "steps": params["steps"],
            "cfg_scale": params["cfg"], "sampler_name": params["sampler"], "scheduler": params["scheduler"],
            "seed": -1, "save_images": False,
            "override_settings": {
                "sd_model_checkpoint": params["checkpoint"],
                "forge_additional_modules": [files.get(m, m) for m in params["modules"]],
            },
            "override_settings_restore_afterwards": False,
        }
        if portraits:
            guide = params["guide"]
            # Forge skips portraits it was shown last time, even when the model was unloaded since. A slightly different size makes it look again.
            self._side = 1024 if self._side <= 912 else self._side - 16
            body["override_settings"] |= {guide["option"]: True, "reference_max_side": self._side}
            body["override_settings_restore_afterwards"] = True  # the player's own Forge stays as it was
            body["alwayson_scripts"] = {STITCH: {"args": [True, [base64.b64encode(p).decode() for p in portraits]]}}
            if guide["lora"]:
                body["prompt"] += f" <lora:{guide['lora']}:1>"
            if guide["krea"]:  # how closely to follow the portraits, and beside the picture instead of on top, so that the pose is free
                body["alwayson_scripts"][KREA_EDIT] = {"args": [True, 2.0, "beside", 2.0, "beside", "fit", 768, False]}
        try:
            response = await self._http.post("/txt2img", json=body, timeout=httpx.Timeout(3600, connect=5))
        except httpx.TransportError as exc:
            raise ImageError("The connection to Forge Neo broke while it was drawing.") from exc
        if not response.is_success:
            try:
                detail = response.json()
                detail = detail.get("errors") or detail.get("detail") or detail
            except ValueError:
                detail = response.text[:300]
            raise ImageError(f"Forge Neo reported an error: {detail}")
        images = response.json().get("images") or []
        if not images:
            raise ImageError("Forge Neo returned no image.")
        return base64.b64decode(images[0].split(",")[-1])

    async def progress(self) -> float:
        try:
            response = await self._http.get("/progress", params={"skip_current_image": "true"})
            return float(response.json().get("progress") or 0)
        except (httpx.TransportError, ValueError):
            return 0.0

    async def interrupt(self) -> None:
        try:
            await self._http.post("/interrupt")
        except httpx.TransportError:
            pass

    async def unload(self) -> None:
        """Give the graphics card back, and wait until it is free. Never in the middle of someone's picture."""
        deadline = time.monotonic() + 120
        while await self.busy():  # it can also be drawing something the player started in Forge itself
            if time.monotonic() > deadline:
                log.warning("Forge is still drawing, so its models stay on the graphics card")
                return
            await asyncio.sleep(0.5)
        try:
            for _ in range(3):
                await self._http.post("/unload-checkpoint", timeout=60)
                memory = await self.memory()
                if not memory or memory[0] < SMALL:
                    return
                await asyncio.sleep(0.5)
        except httpx.TransportError:
            pass
        log.warning("Forge kept its models on the graphics card")

    async def memory(self) -> tuple[int, int] | None:
        """Bytes on the graphics card: held by Forge, and free. None when Forge doesn't tell."""
        try:
            cuda = (await self._http.get("/memory")).json()["cuda"]
            return int(cuda["reserved"]["current"]), int(cuda["system"]["free"])
        except (httpx.TransportError, ValueError, KeyError, TypeError):
            return None

    async def busy(self) -> bool:
        try:
            state = (await self._http.get("/progress", params={"skip_current_image": "true"})).json().get("state") or {}
            return bool(state.get("job_count"))
        except (httpx.TransportError, ValueError):
            return False


class ForgeHost:
    """Finds the Forge to use, starting the app's own copy when needed."""

    def __init__(self, config: Config, transport: httpx.AsyncBaseTransport | None = None):
        self.places = Places(config.db_path.parent, config.work)
        self._log_path = config.work / "forge.log"
        self._transport = transport
        self._process = None
        self._mode = ""
        self._makers: dict[str, ForgeNeo] = {}

    def _for(self, url: str) -> ForgeNeo:
        if url not in self._makers:
            self._makers[url] = ForgeNeo(url, self._transport)
        return self._makers[url]

    def _own(self) -> ForgeNeo:
        return self._for(f"http://127.0.0.1:{image_server.DEFAULT_PORT}")

    async def current(self, values: Values) -> ImageMaker | None:
        """The running image maker, or None. Never starts anything."""
        own = self._own()  # asked at the same time, because Windows takes over a second to say that nothing is there
        players, up = await asyncio.gather(self._players(values), own.is_up())
        return players or (own if up else None)

    async def _players(self, values: Values) -> ForgeNeo | None:
        """The Forge at the address in the settings, while it answers. It is closed at times, and then the app's own copy does the work."""
        if not values["images.forge_url"]:
            return None
        maker = self._for(checked_url(values["images.forge_url"]))
        return maker if await maker.is_up() else None

    async def ready(self, values: Values, should_stop) -> ImageMaker:
        if maker := await self._players(values):
            return maker
        mode = values["images.mode"]
        maker = self._own()
        if self._process and self._process.poll() is None and self._mode != mode:
            await self.shut_down()
        if await maker.is_up():
            return maker
        if self._process is None or self._process.poll() is not None:
            if not values["images.forge_folder"]:
                raise ImageError("Pictures need Forge Neo. Get it under Settings, Install, or give the folder of yours under Settings, Images.")
            folder = values["images.extra_model_folder"]
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with open(self._log_path, "wb") as output:
                    self._process = image_server.start(
                        self.places.fill(values["images.forge_folder"]), image_server.DEFAULT_PORT, values["images.cpu_threads"],
                        [folder] if folder and Path(folder).is_dir() else [], mode, output, self.places.work / "forge", self.places.root / "models",
                    )
            except OSError as exc:
                raise ImageError(str(exc)) from exc
            self._mode = mode
        deadline = time.monotonic() + 300
        while not await maker.is_up():
            if should_stop():
                raise Stopped
            if self._process.poll() is not None:
                raise ImageError(f"Forge Neo stopped while starting. Details are in {self._log_path}.")
            if time.monotonic() > deadline:
                raise ImageError(f"Forge Neo took too long to start. Details are in {self._log_path}.")
            await asyncio.sleep(1)
        return maker

    async def only(self, maker: ImageMaker) -> None:
        """One Forge is enough: once the player's own draws, the app's copy is closed. Only the queue calls this, so it never ends a picture in the making."""
        if maker is not self._own():
            await self.shut_down()

    async def unload(self, values: Values) -> list[str]:
        """The player wants the memory back. The own copy ends, and starts again for the next picture; one at the player's address only gives its models back."""
        gone = []
        own = self._own()
        if self._process and self._process.poll() is None:
            await self.shut_down()
            gone.append("the app's own Forge Neo")
        players, up = await asyncio.gather(self._players(values), own.is_up())
        for maker in dict.fromkeys(m for m in (players, own if up else None) if m):
            for _ in range(20):  # what was just stopped takes a moment to end
                if not await maker.busy():
                    break
                await asyncio.sleep(0.5)
            else:
                raise ImageError("Forge Neo is drawing something you started there, so it keeps its models.")
            await maker.unload()
            if (memory := await maker.memory()) and memory[0] >= SMALL:
                raise ImageError("Forge Neo didn't give its models back.")
            gone.append(f"the models of Forge Neo at {maker.url}")
        return gone

    async def shut_down(self) -> None:
        """Stops only the copy this app started."""
        if self._process and self._process.poll() is None:
            self._process.terminate()
            await asyncio.to_thread(self._process.wait)
        self._process = None


def checked_url(url: str, program: str = "Forge", port: int = 7860) -> str:
    parts = urlparse(url)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
        raise ImageError(f"The {program} address must be on this PC, such as http://127.0.0.1:{port}.")
    return url.rstrip("/")


# --- writing the prompt ---

# One set of things for each age. Models copy such examples, so `not_said` takes them out again.
ERA_EXAMPLES = (
    "a wristwatch on a leather strap, a celluloid collar, a fountain pen in the breast pocket",
    "a flint blade bound with sinew, a necklace of teeth",
    "a lit comm unit on the collar, pressure seams",
    "hand-sewn wool, a bone toggle, an iron ring of keys",
)

PROMPT_WRITER = """You write prompts for an image generator. Describe one picture that fits the story passage.

- 25 to 60 words of concrete, visible things: who, what they wear and do, where, light, mood, viewpoint. With several people, up to 130 words.
- Describe how people and places look instead of naming them; the generator doesn't know the story.
- Every person gets their own description, taken from what is given about them: sex, race (such as drow or dwarf), build, skin, hair, clothing. Never a bare "figure" or "person", and never a race, a sex or features that aren't given. Say where each one stands, so they don't mix.
- The generator only knows the kind of world from you, and makes anything open into the Middle Ages. So the time and technology of this world must show in the picture: in the cut and material of the clothes, \
in what people carry, in buildings, machines and light. Where a look could belong to any time, such as a tunic or a cloak, keep it and say how this world makes it. Never put into the picture what this world doesn't have.
- setting: the kind of world in two to eight words that an image generator knows, taken from what is given about this world, whichever it is, such as "1920s big city, early electricity", "steam-powered fantasy empire", "present-day small town" or "space opera, worn high technology". No names.
- setting names the level of technology first, not beliefs, powers or empires.
- era: made things in plain view that tell the time and technology of this very world, 8 to 25 words, only what the prompt doesn't say yet. With a person: on their clothes, collar, ears, wrists or belt. \
Take them from what is given about this world, and choose what no other kind of world has. Never copy these examples: 1920s "{ERA_0}"; \
Stone Age "{ERA_1}"; far future "{ERA_2}"; Middle Ages "{ERA_3}". \
Where a world mixes ages, such as magic beside steam engines or ruins of a high culture, show the mix.
- English only. No quotes, no story text, no style words such as "painting" or "photo".
- For a place without people, describe only the place.
""" + restrictions.PICTURE_RULE
for _i, _example in enumerate(ERA_EXAMPLES):
    PROMPT_WRITER = PROMPT_WRITER.replace(f"{{ERA_{_i}}}", _example)


# With people from the story: their looks are added from the cards afterwards, the same in every picture.
SCENE_WRITER = PROMPT_WRITER.replace(
    next(line for line in PROMPT_WRITER.splitlines() if line.startswith("- Every person gets")),
    "- Call each person you are given exactly by the words in quotes, such as \"the female drow\", every time. Never use a name, and never describe their body, face, hair or clothes: "
    "that is added afterwards. Do say where each one stands, what they do and hold, the look on their face, and what the passage did to them, such as mud up to the knees or a bandaged arm.\n"
    "- Others, such as a crowd, get a few words of their own.")


FIRST_FRAME = ("- This picture is the first frame of a video. Show the instant just before the main action begins, with everyone who takes part in view at least to the knees, "
               "the things they will use visible, and room to move.")


def short_setting(value: str) -> str:
    value = " ".join(value.split()).strip(" .,\"")
    return "" if len(value) > 90 or restrictions.unsafe(value) else value


class ImagePrompt(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    setting: str = Field("", description="The kind of world, two to eight words")
    era: str = Field("", description="Concrete things in this picture that show the time and technology, 8 to 25 words")
    prompt: str

    @field_validator("setting")
    @classmethod
    def short(cls, value: str) -> str:
        return short_setting(value)

    @field_validator("era")
    @classmethod
    def only_things(cls, value: str) -> str:
        value = " ".join(value.split()).strip(" .\"")[:260]
        return "" if restrictions.BARE.search(value) else value

    @field_validator("prompt")
    @classmethod
    def presentable(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("the prompt is empty")
        if restrictions.unsafe(value):
            raise ValueError(restrictions.PICTURE_REFUSED)
        return value


def words_for_world(setting: str, atlas) -> str:
    """The genre from the world's own page, and what the prompt writer calls it."""
    genre = " ".join(str((atlas.head if atlas else {}).get("genre") or "").split()).strip(" .")
    if restrictions.unsafe(genre):  # pictures and videos stay non-explicit in any world
        genre = ""
    known = {w for w in re.findall(r"\w+", genre.casefold())}
    more = [] if known and known <= {*re.findall(r"\w+", setting.casefold())} else [genre]
    start = ", ".join(x for x in (*more, setting) if x)
    return f"{start[:1].upper()}{start[1:]}." if start else ""


def _things(text: str) -> set[str]:
    return {w.removesuffix("s") for w in plain(text).split() if len(w) > 2 and w not in ("the", "and", "with", "from", "her", "his", "their", "its")}


def not_said(era: str, prompt: str) -> str:
    """The things of `era` that the prompt doesn't have yet, without those copied from the examples."""
    copied = {plain(thing) for example in ERA_EXAMPLES for thing in example.split(",")}
    said, new = _things(prompt), []
    for thing in (t.strip(" .") for t in era.split(",")):
        words = _things(thing)
        if words and plain(thing) not in copied and len(words & said) * 3 < len(words) * 2:
            new.append(thing)
            said |= words
    return ", ".join(new)


def in_its_world(answer: ImagePrompt, atlas) -> str:
    """The prompt, with the kind of world first: what comes first counts most, and a plain portrait shows nothing else of it."""
    era = not_said(answer.era, answer.prompt)
    era = f"{era[:1].upper()}{era[1:]}." if era else ""
    prompt = answer.prompt if answer.prompt.endswith((".", "!")) or not era else f"{answer.prompt}."
    return f"{words_for_world(answer.setting, atlas)} {prompt} {era}".strip()


def kind_of_world(atlas) -> str:
    """What the setting leaves out, but a picture needs."""
    head = atlas.head if atlas else {}
    return "\n".join(f"{label}: {head[key]}" for label, key in (("Genre", "genre"),) if head.get(key))


FRAMING = {
    "face": "Only the face of this one person, close up, facing the viewer, filling an upright picture, simple background.",
    "shoulders": "Head and shoulders of this one person, facing the viewer, face in the upper half of an upright picture, simple background.",
    "three_quarter": "This one person from the head down to the thighs, turned slightly to the side, in an upright picture with a simple background. Say what they wear.",
    "whole": "This one person whole, from head to feet, standing in an upright picture with a simple background, with room above the head and below the feet. Say what they wear, down to the shoes.",
}


def right_now(story: dict, person: dict, subject: str) -> str:
    """How someone is at this moment, for a picture that shows it."""
    state = story["state"]
    sheet = (state.get("sheet") or {}).get(story.get("rules_mode")) or {}
    conditions = sheet.get("conditions") if subject == "player" else person.get("conditions")
    facts = [person.get("health") if person.get("health") not in ("", "unhurt", None) else "", ", ".join(conditions or [])]
    parts = ["Show them as they are at this moment, which the text below tells: the look on their face, their pose, what they wear and hold, dirt or bandages, and the light. "
             "Put the mood into what can be seen, such as wide eyes and a hand over the mouth for shock. Still only this one person."]
    if facts := [f for f in facts if f]:
        parts.append(f"Their state: {'; '.join(facts)}")
    if subject == "player" or person.get("here"):
        place = (state.get("locations") or {}).get(here(state)) or {}
        parts += [surroundings(place)] if surroundings(place) else []
        parts.append(f"The newest part of the story: {chr(10).join(t['text'] for t in story['turns'][-3:])[-3000:] or story['opening'][-3000:]}")
    elif person.get("meetings"):
        parts.append(f"When they were last seen: {person['meetings'][-1]}")
    return "\n".join(parts)


def describe_subject(story: dict, image: dict, framing: str = "shoulders") -> str:
    """The part of the story the picture is about."""
    player, wishes = story["player"], image.get("params") or image
    parts = [f"World: {setting(story)}", kind_of_world(story.get("atlas")), f"Tone: {story['tone']}"]
    if image["kind"] in ("character", "location"):
        found = subject_of(story, image["kind"], image["subject"], bool(wishes.get("right_now")))
        look = found.get("looks") or found.get("description") or ""
        kind = "Portrait of this character" if image["kind"] == "character" else "View of this place"
        parts.append(f"{kind}: {found['name']}. {appearance(found, bool(wishes.get('right_now'))) if image['kind'] == 'character' else look}")
        if image["kind"] == "character":
            if found.get("looks") and (who := ", ".join(x for x in (found.get("role"), found.get("faction")) if x)):
                parts.append(f"What they are in this world, for their clothes and gear: {who}")
            parts.append(FRAMING[wishes.get("framing") or framing])
            if wishes.get("right_now"):
                parts.append(right_now(story, found, image["subject"]))
        if image["kind"] == "location":
            minutes = story["state"].get("minutes", 480)
            parts.append(surroundings(found))
            parts.append(f"Time of day: {minutes // 60:02d}:{minutes % 60:02d}")
            parts.append("A wide view of the empty place: no people, no animals, no text.")
        return "\n".join(parts)
    people = cast(story, image)
    parts.append("The people, and what to call them:")
    parts += [f'- "{p["label"]}" is {p["name"]}' + (", the player's character, who the passage may call \"you\"" if p["id"] == "player" else "") for p in people]
    for place in (story["state"].get("locations") or {}).values():
        if story["state"].get("location") == place["name"]:
            parts.append(f"Place here: {place['name']}. {place.get('looks') or place.get('description') or ''}")
            parts.append(surroundings(place))
    if image["kind"] == "scene":
        parts.append(f"In the picture: {len(people)} {'person' if len(people) == 1 else 'people'}, no more: {', '.join(p['label'] for p in people)}. Count them right.")
    turns = story["turns"]
    if image["kind"] == "entry":
        index = next((i for i, t in enumerate(turns) if t["id"] == image["turn_id"]), None)
        if index is None:
            raise NotFound("That entry no longer exists.")
        if index:
            parts.append(f"Just before: {turns[index - 1]['text'][-800:]}")
        parts.append(f"Passage to picture: {turns[index]['text'][-3000:]}")
    else:
        recent = "\n".join(t["text"] for t in turns[-3:])
        if wishes.get("for_video"):
            parts.append(f"This picture is the first frame of a video of this passage: {recent[-3500:] or story['opening']}")
            if wishes.get("first_moment"):
                parts.append(f"How the video begins; show its very first moment: {wishes['first_moment']}")
        else:
            parts.append(f"Picture the scene as it is at the end of this passage: {recent[-3500:] or story['opening']}")
    return "\n".join(parts)


def here(state: dict) -> str | None:
    """The id of the place the player is at."""
    return next((k for k, p in (state.get("locations") or {}).items() if p["name"] == state.get("location")), None)


def dressed(card: dict, now: bool, most: int = 160) -> str:
    """What someone wears in a picture: with `now` what they have on at this moment, else their usual clothes. Those too when the other can't be shown."""
    for text in (card.get("wears") if now else "", card.get("usual_clothes")):
        text = " ".join((text or "").split()).strip(" .")
        if text and restrictions.wearable(text):
            text = re.sub(r"^(?:wearing|wears|dressed in|clad in)\s+", "", text, flags=re.IGNORECASE)
            if len(text) > most:
                text = text[:most].rsplit("," if "," in text[:most] else " ", 1)[0].rstrip(" ,;")
            return f"Wearing {text}"
    return ""


def other_clothes(card: dict) -> bool:
    """Do they wear something else than usual, that can be shown?"""
    return bool(card.get("wears")) and dressed(card, True) != dressed(card, False)


def body_of(card: dict, now: bool) -> str:
    """The looks. Where they still speak of clothes, those go as soon as others are worn."""
    looks = (card.get("looks") or "").strip()
    return bodily(looks) if now and other_clothes(card) and card.get("clothes_apart") != "yes" else looks


def appearance(person: dict, now: bool = False) -> str:
    """What a card says for a picture, the lasting facts first."""
    age = person.get("age")
    facts = [outline(person), f"{age} years old" if isinstance(age, int) and restrictions.is_adult(age) else ""]
    looks = body_of(person, now) or (person.get("role") or "")
    return ". ".join(x for x in (", ".join(f for f in facts if f), looks.strip().rstrip("."), dressed(person, now)) if x)


def player_looks(story: dict, now: bool = False) -> str:
    """The description too: it is where most players say what they are. Without their clothes, as far as those have a place of their own."""
    details = story["state"].get("player") or {}
    looks, about = body_of(details, now), story["player"]["description"]
    if now and other_clothes(details):
        about = bodily(about)
    species = ((story["state"].get("sheet") or {}).get(story.get("rules_mode")) or {}).get("species") or ""
    return " ".join(x for x in (f"{species.replace('-', ' ')}." if species and isinstance(species, str) else "", looks, about[:600] if looks else about) if x)


def surroundings(place: dict) -> str:
    facts = [f"{k}: {place[k]}" for k in ("terrain", "weather", "temperature", "light", "things") if place.get(k)]
    return f"Conditions there, to show in the picture: {'. '.join(facts)}" if facts else ""


def sex_of(pronouns: str, looks: str) -> str:
    """The player's character has no field for it. Their pronouns say it, else their description. Without either it stays open."""
    if re.search(r"\bthey\b", pronouns, re.I):
        return ""
    return next((w for w in (*in_words(pronouns).split(), *in_words(looks).split()) if w in ("female", "male")), "")


def subject_of(story: dict, kind: str, subject: str | None, now: bool = False) -> dict:
    if kind == "character" and subject == "player":
        looks, details = player_looks(story, now), story["state"].get("player") or {}
        return {"name": story["player"]["name"], "looks": looks, "usual_clothes": details.get("usual_clothes"), "wears": details.get("wears"), "clothes_apart": "yes", "sex": sex_of(details.get("pronouns") or "", looks)}
    found = (story["state"].get(f"{kind}s") or {}).get(subject)
    if not found:
        raise NotFound(f"That {kind} no longer exists.")
    if kind == "character" and not found.get("sex"):  # their own words may say it
        card = Person(**found)
        guess(card)
        found = {**found, "sex": card.sex, "race": found.get("race") or card.race}
    return found


KIND_VIEW = {
    "item": "This object alone, large in the picture, on a plain background. No people.",
    "creature": "One typical animal or being of this kind, whole, in its usual surroundings.",
    "race": restrictions.PEOPLE_VIEW,
    "culture": restrictions.PEOPLE_VIEW,
    "faction": restrictions.GROUP_VIEW,
}


def describe_card(atlas, card: dict, framing: str = "shoulders") -> str:
    """What anyone could see of it. Its secrets stay out, or the picture would give them away."""
    head, data = atlas.head, card.get("data") or {}
    parts = [f"World: {head['name']}. {head['summary']}", kind_of_world(atlas)]
    if head.get("tone"):
        parts.append(f"Tone: {head['tone']}")
    look = card.get("looks") or f"{card['summary']} {card.get('description', '')}"
    parts.append(f"To picture: {card['name']} ({data.get('kind') or data.get('role') or card['type']}). {look.strip()[:1500]}")
    if on := dressed(card, False, 400):
        parts.append(f"{on}.")
    if card["type"] == "character":
        parts.append(FRAMING[framing])
        if isinstance(data.get("age"), int):
            parts.append(f"Age: {data['age']}")
    elif card["type"] == "location":
        parts.append(surroundings(data))
        parts.append("A wide view of the empty place: no people, no animals, no text.")
    else:
        parts.append(KIND_VIEW.get(card["type"], "One object, place or scene that stands for it. No text."))
    return "\n".join(p for p in parts if p)


def kind_of(card: dict) -> str:
    return card["type"] if card["type"] in ("character", "location") else "card"


async def write_card_prompt(roles: Roles, atlas, card_id: str) -> str:
    card = atlas.cards.get(card_id)
    if card is None:
        raise NotFound("That card no longer exists.")
    return in_its_world(await roles.ask(None, PROMPT_WRITER, describe_card(atlas, card, roles.values()["images.portrait_framing"]), ImagePrompt, 350), atlas)


def picture_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from the start of a PNG."""
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return (width, height) if width and height else None


def read_picture(data: bytes) -> bytes:
    """The browser turns every picture into a PNG before sending it."""
    if len(data) > 20_000_000:
        raise Invalid("That picture is too large.")
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise Invalid("That isn't a PNG picture.")
    return data


async def write_prompt(roles: Roles, story: dict, image: dict) -> str:
    writer = SCENE_WRITER if image["kind"] in ("scene", "entry") else PROMPT_WRITER
    if (image.get("params") or {}).get("for_video"):
        writer += "\n" + FIRST_FRAME
    answer = await roles.ask(story["id"], writer, describe_subject(story, image, roles.values(story["id"])["images.portrait_framing"]), ImagePrompt, 450)
    return in_its_world(answer.model_copy(update={"prompt": with_people(answer.prompt, story, image)}), story.get("atlas"))


def unguessed(prompt: str) -> str:
    """Told nothing about the sex, the model that writes the prompt likes to make a man of them."""
    for pattern, word in ((r"\b(?:wo)?man\b", "person"), (r"\b(?:fe)?male (?=\w)", ""), (r"\b(?:fe)?male\b", "person"), (r"\bhis\b|\bher(?= [a-z])", "their"), (r"\bhers\b", "theirs"), (r"\b(?:him|her)\b", "them"), (r"\bs?he\b", "the person")):
        prompt = re.sub(pattern, lambda m: word.capitalize() if m[0][0].isupper() else word, prompt, flags=re.I)
    return prompt


def with_people(prompt: str, story: dict, image: dict) -> str:
    """Models still leave out what someone is. A portrait then gets it added from the card."""
    if image["kind"] in ("scene", "entry"):
        return with_looks(prompt, cast(story, image), image["kind"] == "scene")
    if image["kind"] != "character":
        return prompt
    person = subject_of(story, "character", image["subject"])
    if image["subject"] == "player" and not person["sex"]:
        prompt = unguessed(prompt)
    text = prompt.casefold()
    race, sex = (person.get("race") or "").casefold(), (person.get("sex") or "").casefold()
    words = {"female": r"\b(fe\w*male|wom[ae]n|lad(y|ies)|girls?)\b", "male": r"\b(males?|m[ae]n|boys?)\b"}.get(sex)
    if (race and race not in text) or (words and not re.search(words, text)):
        line = outline(person)
        return f"{line[:1].upper()}{line[1:]}. {prompt}"
    return prompt


# --- the same people in every picture ---

def fixed_look(text: str, limit: int) -> str:
    """The same words from a card every time, so that nobody changes from picture to picture."""
    parts = [p for p in re.split(r"(?<=[.;,!?])\s+", " ".join(text.split())) if not restrictions.BARE.search(p)]
    return whole_sentences(" ".join(parts), limit).strip(" .,;")


def cast(story: dict, image: dict) -> list[dict]:
    """Who can be in a picture of the story: the player first, then those the newest text names, then the others.

    Each gets a `label`, such as "the female drow", which the prompt uses in place of a name. `people` in the params (id: label) are
    those the prompt was written for.
    """
    state, turns = story["state"], story["turns"]
    everyone = state.get("characters") or {}
    kept = (image.get("params") or {}).get("people")
    text = next((t["text"] for t in turns if t["id"] == image.get("turn_id")), "") if image["kind"] == "entry" else "\n".join(t["text"] for t in turns[-2:])
    named = {k for k, p in everyone.items() if mentions(Person(**p), plain(text))}
    if kept:
        keys = [k for k in kept if k == "player" or k in everyone]
    elif image["kind"] == "entry":
        keys = ["player", *(k for k in everyone if k in named)]
    else:
        keys = ["player", *sorted((k for k, p in everyone.items() if p.get("here")), key=lambda k: k not in named)]
    found = []
    then = worn_then(turns, image) if image["kind"] == "entry" else None
    if then:  # an older passage is pictured in the clothes of its time
        everyone = {k: {**p, "wears": then[k]} if k in then else p for k, p in everyone.items()}
        state = {**state, "player": {**(state.get("player") or {}), "wears": then["player"]}}
        story = {**story, "state": {**state, "characters": everyone}}
    for key in keys:
        if key == "player":
            details = state.get("player") or {}
            words = f"{details.get('pronouns') or ''} {player_looks(story)}"
            found.append({"id": key, "name": story["player"]["name"], "names": [story["player"]["name"]], "kind": in_words(words) or "main character", "look": player_looks(story, True), "card": details})
        else:
            card = Person(**everyone[key])
            guess(card)
            p = card.model_dump()
            age = p.get("age")
            young = restrictions.known_minor(age)
            kind = " ".join(x for x in ("young" if young else "", outline(p).lower()) if x) or (p.get("role") or "").split(",")[0].strip().lower()[:40] or "person"
            look = ". ".join(x for x in (f"{age} years old" if isinstance(age, int) and restrictions.is_adult(age) else "", body_of(p, True)) if x)
            found.append({"id": key, "name": p["name"], "names": [n for n in (p["name"], *(p.get("aliases") or [])) if n[:1].isupper() and not descriptive(n)], "kind": kind, "look": look, "card": p})
    limit = 320 if len(found) <= 3 else 200
    seen: dict[str, int] = {}
    kinds = [{"female": "woman", "male": "man", "young female": "girl", "young male": "boy"}.get(f["kind"], f["kind"]) for f in found]
    for person, kind in zip(found, kinds):
        seen[kind] = seen.get(kind, 0) + 1
        order = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth")
        person["label"] = f"the {order[min(seen[kind], 8) - 1]} {kind}" if kinds.count(kind) > 1 else f"the {kind}"
        card = person.pop("card")
        clothes, person["other_clothes"] = dressed(card, True, limit // 2), other_clothes(card)
        body = fixed_look(person["look"], max(limit - len(clothes), limit // 2) if clothes else limit)
        person["look"] = ". ".join(x for x in (body if body.casefold() != person["kind"].casefold() else "", clothes) if x)
        if person["look"].casefold() == person["kind"].casefold():
            person["look"] = ""
        if kept:  # as in the prompt that was written then
            person["label"] = kept[person["id"]] or person["label"]
    return found


def worn_then(turns: list[dict], image: dict) -> dict[str, str] | None:
    """What everyone wore after an entry: {id: `wears`}, from what was saved with it."""
    turn = next((t for t in turns if t["id"] == image.get("turn_id")), None)
    saved = turn and turn.get("versions") and turn["versions"][turn["active_version"]].get("state_snapshot")
    if not saved:
        return None
    return {k: p.get("wears") or "" for k, p in (saved.get("characters") or {}).items()} | {"player": (saved.get("player") or {}).get("wears") or ""}


def by_label(prompt: str, people: list[dict]) -> str:
    """Models still use names now and then, which no picture or video model knows."""
    for person in people:
        for name in sorted(person["names"], key=len, reverse=True):
            first = name.split()[0]
            for n in dict.fromkeys((name, first if len(first) > 2 and first.casefold() not in NAME_FILLER else name)):
                prompt = re.sub(rf"\b(?:[Tt]he )?{re.escape(n)}\b", person["label"], prompt)
    return re.sub(r"(^|[.!?] )t(he )", r"\1T\2", prompt)


def looks_of(prompt: str, people: list[dict], everyone: bool) -> list[str]:
    """What those in the prompt look like, from their cards, word for word."""
    shown = [p for p in people if everyone or re.search(rf"\b{re.escape(p['label'])}\b", prompt, re.IGNORECASE)]
    return [f"{p['label'][:1].upper()}{p['label'][1:]}: {p['look']}." if p["look"] else f"Also there: {p['label']}." for p in shown
            if p["look"] or not re.search(rf"\b{re.escape(p['label'])}\b", prompt, re.IGNORECASE)]


def with_looks(prompt: str, people: list[dict], everyone: bool) -> str:
    """The model says where people are and what they do. What they look like is added."""
    prompt = by_label(prompt, people)
    if not everyone and not any(re.search(rf"\b{re.escape(p['label'])}\b", prompt, re.IGNORECASE) for p in people) or not people:
        return prompt
    return " ".join([prompt, *looks_of(prompt, people, everyone), restrictions.CLOTHED])


@dataclass(frozen=True)
class Guide:
    """A kind of image model that can be shown portraits, so that faces stay the same. All of this is part of Forge Neo or was added to it by the player."""

    pattern: str
    most: int  # portraits at once
    option: str  # Forge's own switch for it
    lora: str = ""  # one it needs, as a pattern


STITCH = "imagestitch integrated"
KREA_EDIT = "krea 2 edit v2"
GUIDES = (
    Guide(r"klein", 4, "klein_do_reference"),
    Guide(r"krea", 2, "krea2_do_reference", r"krea.?2.*identity.*edit"),
    Guide(r"qwen.?image.?2\.1", 3, "qwen21_do_reference"),
)


def guide_for(checkpoint: str, mode: str, tools: dict) -> tuple[Guide | None, str, str]:
    """How this image model takes portraits, with the LoRA to use; or why it can't."""
    guide = next((g for g in GUIDES if re.search(g.pattern, checkpoint, re.IGNORECASE)), None)
    if mode == "cpu":
        return None, "", "Pictures made on the processor follow the text only."
    if not guide:
        return None, "", "This image model can't be shown portraits, so it followed the text only."
    if STITCH not in tools["scripts"]:
        return None, "", "This Forge can't show portraits to the image model, so it followed the text only."
    fitting = sorted((n for n in tools["loras"] if guide.lora and re.search(guide.lora, n, re.IGNORECASE)), reverse=True)
    if guide.lora and not fitting:
        return None, "", "Krea 2 needs the LoRA “Krea 2 Identity Edit” for portraits, and this Forge doesn't have it. It followed the text only."
    return guide, fitting[0] if fitting else "", ""


# --- the queue ---


class Stopped(Exception):
    pass


class ImageQueue:
    """Draws one image at a time. The story always comes first: nothing here can delay or lose a turn for long."""

    def __init__(self, store: Store, roles: Roles, llm: LLMClient, generator: Generator, host: ForgeHost, folder: Path):
        self.store, self.roles, self.llm, self.generator, self.host = store, roles, llm, generator, host
        self.folder = folder
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._current: str | None = None
        self._progress = 0.0
        self._stop_reason = ""  # "cancel" or "yield"
        self.card = llm.card
        self._closing = False
        self.reserved = False  # while the Install page tries out the image maker
        self._sent_away = False  # did a picture make the story model leave the graphics card?
        self._last_story: str | None = None
        self.on_player: Callable[[str, Path], None] | None = None  # a portrait of the player's character was made
        self.voices = None  # set by voices.py
        self.videos = None  # set by videos.py, which shares this queue
        generator.before_reply = self.yield_card
        generator.after_reply = self.after_reply

    def start(self) -> None:
        self.store.requeue_unfinished_images()
        self._worker = asyncio.create_task(self._work())
        self._wake.set()

    def making(self) -> dict | None:
        """The picture or video that is being made now."""
        return self.store.get_image(self._current) if self._current else None

    def wake(self) -> None:
        self._wake.set()

    async def close(self) -> None:
        self._closing = True
        if self._worker:
            self._worker.cancel()
            await asyncio.wait({self._worker})
        await self.host.shut_down()
        if self.videos:
            await self.videos.host.shut_down()
        if self.voices:
            await self.voices.close()

    def path(self, image_id: str, media: str = "picture") -> Path:
        return self.folder / f"{image_id}.{'mp4' if media == 'video' else 'png'}"

    def view(self, image: dict) -> dict:
        used = [{"kind": k.split(":")[1], "subject": k.split(":")[2], "at": at} for k, at in (image["params"].get("uses") or {}).items() if k.split(":")[0] == image.get("seen_in", image["story_id"])]
        return {**image, "used_for": used, "progress": self._progress if image["id"] == self._current else 0}

    # --- requests from the player ---

    def add(self, story_id: str, kind: str, turn_id: int | None, subject: str | None, prompt: str | None, wishes: dict | None = None) -> dict:
        if kind in ("character", "location"):
            subject_of(self.store.get_story(story_id), kind, subject)
        if kind == "entry" and turn_id is None:
            raise Invalid("Choose an entry to illustrate.")
        wishes = dict(wishes or {})
        like = wishes.pop("like", None)
        if kind in ("scene", "entry"):
            wishes["people"] = self.people_of(story_id, like) or {p["id"]: p["label"] for p in cast(self.store.get_story(story_id), {"kind": kind, "turn_id": turn_id})}
        image = self.store.add_image(story_id, kind, turn_id, subject, (prompt or "").strip() or None)
        if wishes := {k: v for k, v in wishes.items() if v}:
            self.store.update_image(image["id"], params={**image["params"], **wishes})
            image = self.store.get_image(image["id"])
        self._wake.set()
        return image

    def people_of(self, story_id: str, image_id: str | None) -> dict[str, str]:
        """Who an earlier version shows, and what its prompt calls them. The scene may have moved on since."""
        image = self.store.get_image(image_id) if image_id else None
        return (image["params"].get("people") or {}) if image and image["story_id"] == story_id else {}

    def portrait_of(self, story_id: str, key: str) -> Path | None:
        """The portrait the card shows. A scene chosen as a portrait can hold other faces, so it doesn't count."""
        story = self.store.get_story(story_id)
        keys = [key, *((story["state"].get("characters") or {}).get(key) or {}).get("merged", [])]
        found = next((c for k in keys if (c := self._chosen(story_id, "character", k))), None)
        if not found:
            done = [i for i in self.of_story(story_id) if i["kind"] == "character" and i["subject"] in keys and i["status"] == "done" and self.path(i["id"]).is_file()]
            found = done[-1] if done else None
        return self.path(found["id"]) if found and found["kind"] == "character" else None

    def dressed_anew(self, story_id: str, person: dict, portrait: Path, now: bool = True) -> bool:
        """Is somebody to be shown in other clothes than on their portrait? One made "as they are right now" may show any."""
        if "other_clothes" not in person:  # a portrait after another one
            state = self.store.get_story(story_id)["state"]
            card = (state.get("player") if person["id"] == "player" else (state.get("characters") or {}).get(person["id"])) or {}
            person = {**person, "other_clothes": now and other_clothes(card), "clothed": bool(dressed(card, now))}
        try:
            then = bool(self.store.get_image(portrait.stem)["params"].get("right_now"))
        except NotFound:
            then = False
        return person["other_clothes"] or (then and person.get("clothed", "Wearing " in person.get("look", "")))

    async def _guided(self, image: dict, values: Values, params: dict, maker: ImageMaker) -> list[bytes]:
        """The portraits to show the image model, with what to say about them added to the prompt. What came of it is noted for the player."""
        story_id, wishes = image["story_id"], image["params"]
        if not story_id or not values["images.scene_references"]:
            return []
        if image["kind"] == "character" and wishes.get("same_face"):
            people = [{"id": image["subject"], "label": "this"}]
        elif image["kind"] in ("scene", "entry"):
            people = cast(self.store.get_story(story_id), image)
            if image["kind"] == "entry" or len(people) > 1:  # a prompt can leave someone out
                people = [p for p in people if re.search(rf"\b{re.escape(p['label'])}\b", params["prompt"], re.IGNORECASE)] or people[:1]
        else:
            return []
        known = [(p, file) for p in people if (file := self.portrait_of(story_id, p["id"]))]
        if not known:
            params["guide_note"] = "Nobody in it has a portrait yet, so it followed the text only."
            return []
        guide, lora, why = guide_for(params["checkpoint"], values["images.mode"], await maker.tools())
        if not guide:
            params["guide_note"] = why
            return []
        if len(people) > guide.most:  # seen with Krea 2: whoever has no picture of their own gets somebody else's face, or is missing
            params["guide_note"] = f"More people than this image model keeps apart by portraits (up to {guide.most}), so it followed the text only."
            return []
        params["guide"] = {"option": guide.option, "lora": lora, "krea": "krea" in guide.option and KREA_EDIT in (await maker.tools())["scripts"]}
        told = "; ".join(f"{p['label']} is the person in image {n}" for n, (p, _) in enumerate(known, 1))
        params["prompt"] += f". {told[:1].upper()}{told[1:]}. Keep the face, hair and skin from there, but not the pose, the crop or the background."
        for n, (p, file) in enumerate(known, 1):
            if self.dressed_anew(story_id, p, file, bool(wishes.get("right_now"))):
                params["prompt"] += f" {p['label'][:1].upper()}{p['label'][1:]} {'person ' if p['label'] == 'this' else ''}wears other clothes than in image {n}: only those described above."
        left = len(people) - len(known)
        params["guide_note"] = f"Faces guided by {len(known)} {'portrait' if len(known) == 1 else 'portraits'}" + (f"; {left} more {'person follows' if left == 1 else 'people follow'} the text only." if left else ".")
        if "krea" in guide.option and not params["guide"]["krea"]:
            params["guide_note"] += " This Forge lacks the add-on “Krea 2 Edit V2”, so they may look less alike."
        return [file.read_bytes() for _, file in known]

    def after_reply(self, story_id: str) -> None:
        self.picture_new_place(story_id)
        self.picture_world_people(story_id)
        if self.voices:
            self.voices.after_reply(story_id)

    def on_new_card(self, story_id: str, *more) -> None:
        self.picture_new_character(story_id, *more)
        if self.voices:
            self.voices.after_reply(story_id)  # now it is known how they sound

    def picture_world_people(self, story_id: str) -> None:
        """People of a world come with a finished card, so no card of theirs is ever finished in play. They get a portrait when they first turn up.
        Only then: whoever had one taken away isn't given another after every reply."""
        values = self.roles.values(story_id)
        if not values["images.auto_portrait"] or not self._auto_allowed(values):
            return
        try:
            story = self.store.get_story(story_id)
            told = [t["seq"] for t in story["turns"] if t["kind"] == "narrator"]
            before = self.store.state_before(story_id, told[-1]).get("characters") or {} if len(told) > 1 else {}
        except NotFound:
            return
        for key, person in (story["state"].get("characters") or {}).items():
            if person.get("here") and person.get("world_card") and not person.get("card") and not (before.get(key) or {}).get("here"):
                self.picture_new_character(story_id, key)

    def picture_new_place(self, story_id: str) -> None:
        """After a turn: a place seen for the first time gets a picture by itself."""
        values = self.roles.values(story_id)
        if not values["images.auto_location"]:
            return
        try:
            state = self.store.get_story(story_id)["state"]
        except NotFound:
            return
        key = here(state)
        if key and not any(i["kind"] == "location" and i["subject"] == key for i in self.of_story(story_id)):
            self.store.add_image(story_id, "location", None, key, None, auto=True)
            self._wake.set()

    # --- pictures of a world's cards ---

    def of_story(self, story_id: str) -> list[dict]:
        """Its own pictures, after those of the world's cards it has met. The later one is shown."""
        story = self.store.get_story(story_id)
        shared = []
        if story.get("world_id"):
            met = {r["world_card"]: (kind, key) for kind in ("character", "location") for key, r in (story["state"].get(f"{kind}s") or {}).items() if r.get("world_card")}
            for image in self.store.world_images(story["world_id"]):
                if image["status"] == "done" and image["subject"] in met:
                    kind, key = met[image["subject"]]
                    shared.append({**image, "kind": kind, "subject": key, "shared": True})
        return [*({**i, "seen_in": story_id} for i in shared), *self.store.list_images(story_id)]

    def use(self, story_id: str, image_id: str, kind: str, subject: str) -> None:
        """The player chose this picture for someone or somewhere, whatever it was made for. It stays until they choose another."""
        story = self.store.get_story(story_id)
        subject_of(story, kind, subject)
        image = next((i for i in self.of_story(story_id) if i["id"] == image_id), None)
        if not image or image["status"] != "done" or not self.path(image_id).is_file():
            raise Invalid("Only a finished picture of this story can be used.")
        params = self.store.get_image(image_id)["params"]
        self.store.update_image(image_id, params={**params, "uses": {**(params.get("uses") or {}), f"{story_id}:{kind}:{subject}": time.time()}})
        if kind == "location" and story["state"]["locations"][subject].get("picture"):  # chosen the older way, or "none"
            def change(state: dict) -> dict | None:
                place = (state.get("locations") or {}).get(subject)
                if not place or not place.get("picture"):
                    return None
                place["picture"] = ""
                return state
            self.store.map_states(story_id, change)

    def _chosen(self, story_id: str, kind: str, subject: str) -> dict | None:
        key = f"{story_id}:{kind}:{subject}"
        used = [i for i in self.of_story(story_id) if key in (i["params"].get("uses") or {}) and self.path(i["id"]).is_file()]
        return max(used, key=lambda i: i["params"]["uses"][key], default=None)

    def add_for_card(self, world_id: str, card_id: str, prompt: str | None, style: str | None = None, batch: bool = False) -> dict:
        card = self.store.atlas(world_id).cards.get(card_id)
        if card is None:
            raise NotFound("That card no longer exists.")
        image = self.store.add_world_image(world_id, kind_of(card), card_id, (prompt or "").strip() or None, {**({"batch": True} if batch else {}), **({"style_id": style} if style else {})} or None)
        self._wake.set()
        return image

    def add_missing(self, world_id: str, type_: str) -> int:
        """Every card of this type without a picture gets one, whenever nothing else is waiting."""
        have = {i["subject"] for i in self.store.world_images(world_id) if i["status"] not in ("failed", "cancelled")}
        missing = [c["id"] for c in self.store.atlas(world_id).cards.values() if c["type"] == type_ and c["id"] not in have]
        for card_id in missing:
            self.add_for_card(world_id, card_id, None, batch=True)
        return len(missing)

    async def stop_waiting(self, world_id: str) -> None:
        for image in self.store.world_images(world_id):
            if image["status"] == "queued":
                self.store.delete_image(image["id"])
            elif image["id"] == self._current:
                await self.cancel(image["id"])

    def pick(self, image_id: str) -> None:
        image = self.store.get_image(image_id)
        if image["world_id"] is None or image["status"] != "done":
            raise Invalid("Only a finished picture of a world's card can be chosen.")
        self.store.update_image(image_id, params={**image["params"], "picked": time.time()})

    def keep_for_world(self, world_id: str, card_id: str, data: bytes, prompt: str) -> dict:
        """A finished picture, from a file or from a story, becomes the one the card shows."""
        card = self.store.atlas(world_id).cards.get(card_id)
        if card is None:
            raise NotFound("That card no longer exists.")
        self.folder.mkdir(parents=True, exist_ok=True)
        image = self.store.add_world_image(world_id, kind_of(card), card_id, prompt, {"picked": time.time()})
        self.path(image["id"]).write_bytes(data)
        self.store.update_image(image["id"], status="done")
        return self.store.get_image(image["id"])

    def shown(self, world_id: str) -> dict[str, dict]:
        """{card id: the picture it shows}"""
        return {i["subject"]: i for i in self.store.world_images(world_id) if i["status"] == "done" and self.path(i["id"]).is_file()}

    def hand_down(self, world_id: str, card_id: str | None = None) -> None:
        """Before a card or a whole world goes: its stories keep the pictures they show, and the files of the world are removed."""
        for story in self.store.world(world_id)["stories"]:
            images = self.of_story(story["id"])
            own = {(i["kind"], i["subject"]) for i in images if not i.get("shared") and i["status"] == "done"}
            last = {(i["kind"], i["subject"]): i for i in images if i.get("shared")}
            for (kind, key), image in last.items():
                if (kind, key) in own or not self.path(image["id"]).is_file():
                    continue
                if card_id is None or self.store.get_image(image["id"])["subject"] == card_id:
                    self.adopt(story["id"], key, self.path(image["id"]), kind, image["prompt"] or "")
        for image in self.store.world_images(world_id):
            if card_id is None or image["subject"] == card_id:
                if self._current == image["id"]:
                    self._stop_reason = "cancel"
                self.store.delete_image(image["id"])
                self.path(image["id"]).unlink(missing_ok=True)

    def pack(self, world_id: str) -> Path:
        """A .zip with one picture for each card, named after the card."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.folder, prefix="export-", suffix=".zip", delete=False) as out:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:  # a PNG doesn't get smaller
                for card_id, image in self.shown(world_id).items():
                    z.write(self.path(image["id"]), f"{card_id}.png")
        return Path(out.name)

    def unpack(self, world_id: str, file: Path) -> dict:
        cards, taken, left = self.store.atlas(world_id).cards, 0, 0
        try:
            with zipfile.ZipFile(file) as z:
                for entry in z.infolist():
                    card_id = entry.filename.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".png")
                    if entry.is_dir():
                        continue
                    if card_id not in cards or entry.file_size > 20_000_000:
                        left += 1
                        continue
                    try:
                        self.keep_for_world(world_id, card_id, read_picture(z.read(entry)), "From a file")
                        taken += 1
                    except Invalid:
                        left += 1
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as exc:
            raise Invalid("That isn't a .zip file the app can read.") from exc
        return {"taken": taken, "left": left}

    def adopt(self, story_id: str, subject: str, file: Path, kind: str = "character", prompt: str = "Portrait from the library") -> None:
        """A picture made elsewhere, such as the portrait kept in the library, joins the story's pictures."""
        image = self.store.add_image(story_id, kind, None, subject, prompt)
        self.path(image["id"]).write_bytes(file.read_bytes())
        self.store.update_image(image["id"], status="done")

    async def release(self, story_id: str, subject: str) -> None:
        """Someone else takes this place in the story: the old pictures stay in the gallery, but aren't theirs."""
        for image in self.store.list_images(story_id):
            if image["kind"] == "character" and image["subject"] == subject:
                await self.cancel(image["id"])
                self.store.update_image(image["id"], subject=None)
        for video in self.store.list_videos(story_id):
            if video["kind"] == "character" and video["subject"] == subject:
                await self.cancel(video["id"])
                self.store.update_image(video["id"], subject=None)
        key = f"{story_id}:character:{subject}"
        for image in self.of_story(story_id):
            if key in (image["params"].get("uses") or {}):
                self.store.update_image(image["id"], params={**image["params"], "uses": {k: v for k, v in image["params"]["uses"].items() if k != key}})

    def newest(self, story_id: str, subject: str) -> Path | None:
        """The file of the picture chosen for someone, else of the latest finished one."""
        if chosen := self._chosen(story_id, "character", subject):
            return self.path(chosen["id"])
        done = [i for i in self.store.list_images(story_id) if i["kind"] == "character" and i["subject"] == subject and i["status"] == "done" and self.path(i["id"]).is_file()]
        return self.path(max(done, key=lambda i: i["created_at"])["id"]) if done else None

    def picture_new_character(self, story_id: str, key: str) -> None:
        """A card was finished. Someone without described looks, such as a figure everyone knows, gets no guess."""
        values = self.roles.values(story_id)
        if not values["images.auto_portrait"] or not self._auto_allowed(values, "character", key):
            return
        try:
            state = self.store.get_story(story_id)["state"]
            person = state.get("player") if key == "player" else (state.get("characters") or {}).get(key)
        except NotFound:
            return
        if person and person.get("looks") and not any(i["kind"] == "character" and i["subject"] == key for i in self.of_story(story_id)):
            self.store.add_image(story_id, "character", None, key, None, auto=True)
            self._wake.set()

    @staticmethod
    def _auto_allowed(values: Values, kind: str = "character", subject: str | None = None) -> bool:
        if kind == "location":
            return values["images.auto_location"]
        if subject == "player":  # one picture for a whole story, when it begins
            return values["images.auto_portrait"]
        return values["images.mode"] != "turns" or values["images.auto_in_turns"]

    def _next(self) -> dict | None:
        """What the player asked for first, then the place they are at now, then other places."""
        waiting = self.store.queued_images()
        videos = [i for i in waiting if i["media"] == "video"]
        firsts = {v["params"].get("source") for v in videos}  # pictures made only to start a video come right before it
        begins = [i for i in waiting if i["id"] in firsts]
        waiting = [i for i in waiting if i["media"] == "picture" and i["id"] not in firsts]
        if asked := next((i for i in waiting if not i["params"].get("auto") and not i["params"].get("batch")), None):
            return asked
        batch = next((i for i in waiting if i["params"].get("batch")), None)
        waiting = [i for i in waiting if i["story_id"] and i["params"].get("auto") and self._auto_allowed(self.roles.values(i["story_id"]), i["kind"], i["subject"])]
        places = [i for i in waiting if i["kind"] == "location"]
        for image in reversed(places):
            if here(self.store.get_story(image["story_id"])["state"]) == image["subject"]:
                return image
        if places or waiting:
            return next(iter(places or waiting))
        for video in videos:
            if not video["params"].get("paused"):
                return next((i for i in begins if i["id"] == video["params"].get("source")), video)
        return batch  # hundreds of cards must not keep a video waiting

    async def cancel(self, image_id: str) -> None:
        if self._current == image_id:
            self._stop_reason = "cancel"
            return
        image = self.store.get_image(image_id)
        if image["status"] == "queued":
            self.store.update_image(image_id, status="cancelled")
            source = image["params"].get("source") if image["media"] == "video" else None
            if source and self._begins(source):  # it was only wanted for the video
                await self.cancel(source)

    def _begins(self, image_id: str) -> bool:
        try:
            image = self.store.get_image(image_id)
        except NotFound:
            return False
        return bool(image["params"].get("for_video")) and image["status"] in ("queued", "writing", "starting", "drawing")

    def retry(self, image_id: str) -> None:
        image = self.store.get_image(image_id)
        if image["status"] not in ("failed", "cancelled"):
            raise Invalid("Only failed or cancelled images can be retried.")
        if image["media"] == "video":
            self.videos.retry(image)
        self.store.update_image(image_id, status="queued", error=None)
        self._wake.set()

    def delete(self, image_id: str) -> None:
        self.store.get_image(image_id)
        if self._current == image_id:
            raise Invalid("Cancel the image first.")
        self.store.delete_image(image_id)
        self._remove_files(image_id)

    def _remove_files(self, image_id: str) -> None:
        for media in ("picture", "video"):
            self.path(image_id, media).unlink(missing_ok=True)

    def copy_files(self, pairs: list[tuple[str, str, str]]) -> None:
        """For a story that was copied. The same file under a second name takes no room; where that can't be, it is copied. Pictures that are gone stay gone."""
        for old, new, media in pairs:
            here, there = self.path(old, media), self.path(new, media)
            if here.is_file():
                try:
                    os.link(here, there)
                except OSError:
                    shutil.copy2(here, there)

    async def stop_story(self, story_id: str) -> None:
        """Nothing more is made for it. What there is stays."""
        for image in [*self.store.list_images(story_id), *self.store.list_videos(story_id)]:
            if image["status"] in ("queued", "writing", "starting", "drawing"):
                await self.cancel(image["id"])

    def forget_story(self, story_id: str) -> None:
        """Call before deleting a story: its pictures go with it."""
        for image in [*self.store.list_images(story_id), *self.store.list_videos(story_id)]:
            if self._current == image["id"]:
                self._stop_reason = "cancel"
            self._remove_files(image["id"])
        if self.voices:
            self.voices.forget_story(story_id)

    async def yield_card(self) -> None:
        """The narrator wants to write. If an image is on the graphics card, it goes back in the queue."""
        if self.voices:
            await self.voices.give_way()
        if self.card.drawing:
            if self._holds():
                await self.card.free()  # the player chose to let videos finish first
                return
            self._stop_reason = self._stop_reason or "yield"
            await self.card.free()
            return
        values = self.roles.values(None)
        if values["images.mode"] != "turns" or await self.llm.loaded():
            return
        # The story model is about to load. A Forge the player also uses by hand may still fill the card.
        try:
            maker = await self.host.current(values)
        except ImageError:
            return
        memory = await maker.memory() if maker else None
        if memory and memory[0] >= SMALL and not await maker.busy():
            await maker.unload()

    def _holds(self) -> bool:
        """Is a video being made that a reply waits for?"""
        image = self.store.get_image(self._current) if self._current and self.videos else None
        return bool(image and image["media"] == "video" and self.videos.holds(image))

    # --- the worker ---

    async def _work(self) -> None:
        while True:
            image = self._next()
            if image and self.reserved:
                await asyncio.sleep(0.2)
                continue
            if image and self.generator.cards.resting:
                self._wake.clear()
                await self._wake.wait()
                continue
            if image and (image["params"].get("auto") or image["params"].get("batch") or (image["media"] == "video" and not image["params"].get("insist"))) and (self.generator.cards.busy or not self.generator.idle.is_set()):
                await asyncio.sleep(0.2)  # the story's own work comes first; a picture the player asks for meanwhile doesn't wait
                continue
            if image is None:
                if self._sent_away and self._last_story:
                    self.generator.get_ready(self._last_story)
                self._sent_away = False
                self._wake.clear()
                await self._wake.wait()
                continue
            self._current, self._progress, self._stop_reason = image["id"], 0.0, ""
            try:
                await (self.videos.make(image) if image["media"] == "video" else self._make(image))
            except Stopped:
                if image["media"] == "video" and self._stop_reason != "cancel":
                    # It can't go on where it was, only start over. After two times it waits until the player says so.
                    stopped = image["params"].get("stopped", 0) + 1
                    self.store.update_image(image["id"], params={**image["params"], "stopped": stopped, "paused": stopped >= 2})
                self.store.update_image(image["id"], status="cancelled" if self._stop_reason == "cancel" else "queued")
            except NotFound as exc:
                if image["params"].get("auto") or image["params"].get("batch"):  # its place was undone before anyone drew it
                    self.store.delete_image(image["id"])
                else:
                    self.store.update_image(image["id"], status="failed", error=str(exc))
            except (ImageError, LLMError) as exc:
                self.store.update_image(image["id"], status="failed", error=str(exc))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # one bad job must not stop the queue
                log.exception("Image failed")
                self.store.update_image(image["id"], status="failed", error=f"Something went wrong: {exc}")
            finally:
                self._current = None
                self.card.give_back()

    async def _wait(self, work: asyncio.Task, maker: ImageMaker | None = None) -> None:
        """Wait for `work` while watching for cancel or yield."""
        while not work.done():
            await asyncio.wait({work}, timeout=0.5)
            if maker and not work.done():
                self._progress = await maker.progress()
            if self._stop_reason:
                if maker:
                    await maker.interrupt()
                    # On the card, the memory is only free once Forge has really stopped.
                    # While it still loads its models it can miss the first request.
                    deadline = time.monotonic() + 180
                    while self.card.drawing and not work.done() and time.monotonic() < deadline:
                        await asyncio.wait({work}, timeout=2)
                        if not work.done():
                            await maker.interrupt()
                work.cancel()
                await asyncio.wait({work})
                raise Stopped

    async def _make(self, image: dict) -> None:
        story_id = image["story_id"]
        self._last_story = story_id or self._last_story
        values = self.roles.values(story_id)
        if not image["prompt"]:
            self.store.update_image(image["id"], status="writing")
            await self._story_pause()
            work = asyncio.create_task(
                write_prompt(self.roles, self.store.get_story(story_id), image) if story_id
                else write_card_prompt(self.roles, self.store.atlas(image["world_id"]), image["subject"]))
            await self._wait(work)
            image["prompt"] = work.result()
            self.store.update_image(image["id"], prompt=image["prompt"])

        if values["images.mode"] == "turns":
            await self._write_waiting(image)
        self.store.update_image(image["id"], status="starting")
        maker = await self.host.ready(values, lambda: bool(self._stop_reason))
        await self.host.only(maker)
        style = self.style_of(image, values)
        params = self._params(values, image["prompt"], self.remember(await maker.catalog()), style["picture"]) | {"style": style}
        if image["kind"] == "location":
            params["width"], params["height"] = map(int, values["images.location_size"].split("x"))
            params["negative"] = ", ".join(x for x in (params["negative"], "people, person, animals") if x)
        if image["kind"] == "character":  # the cards are upright
            params["width"], params["height"] = 832, 1216
        params |= {k: bool(image["params"].get(k)) for k in ("auto", "batch")} | {k: image["params"][k] for k in ("style_id", "framing", "right_now", "people", "same_face", "for_video", "first_moment") if k in image["params"]}
        portraits = await self._guided(image, values, params, maker)
        takes_turns = values["images.mode"] == "turns"
        if takes_turns:
            await self._story_pause()
            self.card.take()
            work = asyncio.create_task(self._clear_card(maker))
            await self._wait(work)
            work.result()
        self.store.update_image(image["id"], status="drawing", params=params)
        started = time.monotonic()
        try:
            work = asyncio.create_task(maker.draw(params, portraits))
            await self._wait(work, maker)
            data = work.result()
        finally:
            if takes_turns and not self._closing:
                await maker.unload()
            elif takes_turns:  # the app closes, which can't wait long
                await maker.interrupt()
                await asyncio.wait({asyncio.create_task(maker.unload())}, timeout=2)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path(image["id"]).write_bytes(data)
        params["finished"] = time.time()
        self.store.update_image(
            image["id"], status="done", error=None, seconds=round(time.monotonic() - started, 1), params=params)
        if self.on_player and image["story_id"] and (image["kind"], image["subject"]) == ("character", "player") and not params.get("right_now"):
            self.on_player(image["story_id"], self.path(image["id"]))

    async def _write_waiting(self, first: dict) -> None:
        """The prompts of the automatic pictures and the videos that come next, while the story model is still loaded. Otherwise it would load again between two pictures."""
        for image in self.store.queued_images():
            if image["id"] == first["id"] or image["prompt"] or not image["story_id"]:
                continue
            if image["media"] == "video":
                await self._story_pause()
                work = asyncio.create_task(self.videos.write(image))
                await self._wait(work)
                if not work.exception():
                    self.store.update_image(image["id"], prompt=work.result())
                continue
            if not image["params"].get("auto") or not self._auto_allowed(self.roles.values(image["story_id"]), image["kind"], image["subject"]):
                continue
            await self._story_pause()
            work = asyncio.create_task(write_prompt(self.roles, self.store.get_story(image["story_id"]), image))
            await self._wait(work)
            if not work.exception():  # else it is tried again, and reported, when its turn comes
                self.store.update_image(image["id"], prompt=work.result())

    async def _clear_card(self, maker: ImageMaker) -> None:
        """The story model leaves, and its memory is really free, before the image maker loads."""
        if self.voices:
            await self.voices.leave()
        await self.card.quiet()
        self._sent_away = self._sent_away or bool(await self.llm.loaded())
        await self.llm.unload_all()
        before = await maker.memory()
        for _ in range(20):  # Windows gives the memory back a moment after the program has ended
            if not before:
                return
            await asyncio.sleep(0.25)
            now = await maker.memory()
            if not now or now[1] - before[1] < 100_000_000:
                return
            before = now

    async def _story_pause(self) -> None:
        while not self.generator.idle.is_set() or self.generator.cards.choosing():
            if self._stop_reason:
                raise Stopped
            await asyncio.sleep(0.2)

    def style_of(self, image: dict, values: Values) -> dict:
        """The look that goes with the prompt: what was picked for this one, else the style of the story or of all stories."""
        world_id = image["world_id"] or self.store.get_story(image["story_id"])["world_id"]
        of_world = self.store.atlas(world_id).head.get("picture_style", "").strip() if world_id else ""
        return picture_styles.chosen(values, image["params"].get("style_id"), of_world)

    async def lists(self) -> dict:
        """What the menus offer: from Forge, or as it was when Forge last ran. And what "Automatic" stands for."""
        values = self.roles.values()
        maker = await self.host.current(values)
        if maker:
            catalog = self.remember(await maker.catalog())
        else:
            try:
                catalog = json.loads(self._seen.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                catalog = None
        found = {}
        if catalog:
            try:
                usual = self._params(values.but({f"images.{k}": None for k in ("modules", "sampler", "scheduler", "steps", "cfg")}), "", catalog)
                found = {f"images.{k}": usual[k] for k in ("modules", "sampler", "scheduler", "steps", "cfg")}
            except ImageError:
                pass
            found["images.checkpoint"] = auto_checkpoint(catalog["checkpoints"], values["images.mode"])
        return {"running": maker is not None, "catalog": catalog, "automatic": found}

    @property
    def _seen(self) -> Path:
        return self.folder.parent / "forge-lists.json"

    def remember(self, catalog: dict) -> dict:
        try:
            self._seen.parent.mkdir(parents=True, exist_ok=True)
            self._seen.write_text(json.dumps(catalog), encoding="utf-8")
        except OSError:
            log.warning("The lists of the image maker couldn't be kept")
        return catalog

    @staticmethod
    def _params(values: Values, prompt: str, catalog: dict, style: str = "") -> dict:
        checkpoint = values["images.checkpoint"] or auto_checkpoint(catalog["checkpoints"], values["images.mode"])
        if not checkpoint:
            raise ImageError("Forge Neo shows no image models.")
        if checkpoint not in catalog["checkpoints"]:
            raise ImageError(f"The image model “{checkpoint}” is not installed any more. Pick another in the image settings.")
        family = family_of(checkpoint)

        def pick(name: str):
            chosen = values[f"images.{name}"]
            return getattr(family, name) if chosen is None else chosen

        modules = values["images.modules"]
        # First, because models such as Krea 2 take little notice of a style that stands behind a long description.
        words = [style.rstrip(". "), prompt.rstrip(". "), values["images.style_extra"]]
        return {
            "checkpoint": checkpoint,
            "modules": auto_modules(family, catalog["modules"]) if modules is None else modules,
            "sampler": pick("sampler"), "scheduler": pick("scheduler"), "steps": pick("steps"), "cfg": pick("cfg"),
            "width": values["images.width"], "height": values["images.height"],
            "negative": values["images.negative"], "mode": values["images.mode"],
            "prompt": ". ".join(w for w in words[:2] if w) + (f", {words[2]}" if words[2] else ""),
        }
