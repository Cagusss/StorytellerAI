"""Videos from pictures and scenes. They wait in the same queue as the pictures, so that only one thing at a time is on the graphics card."""
import asyncio
import logging
import random
import re
import statistics
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from . import comfy
from .cards import mentions, setting, whole_sentences
from .images import SMALL, UNSAFE, ImageError, ImageQueue, Stopped, cast, here, kind_of_world, picture_size, subject_of, surroundings
from .roles import Roles, StructuredError
from .settings import Values
from .store import Invalid, NotFound
from .video_prompt import CAMERA, CUTS, FROM_PICTURE, LINES, MUSIC, PERSON, PLACE, SOME, WRITER, assemble, beats_for, cuts_for, dull, first_moment, listed, shape, spoken, too_still, words_for
from .world import Person, plain

log = logging.getLogger("storyteller.videos")

OPTIONS = ("seconds", "size", "shape", "width", "height", "quality", "sound", "speech", "smooth", "action", "cuts", "camera", "music", "first_picture")
OWN = ("model", "steps", "seed")  # chosen for one video in place of the settings; kept apart, because the finished video notes what was really used
NEEDED = 8_000_000_000  # bytes that must be free on the graphics card; with less, another program is using it

TEN_SECONDS = 243 * 600_000  # pixels of a ten-second video at 0.6


class Options(BaseModel):
    """What the player chose for one video. Empty: as in the settings."""

    seconds: int | None = Field(None, ge=5, le=15)
    size: Literal["0.4", "0.6", "0.9", "max"] | None = None
    shape: Literal["auto", "16:9", "3:2", "1:1", "2:3", "9:16", "custom"] | None = None
    width: int | None = Field(None, ge=256, le=2048)
    height: int | None = Field(None, ge=256, le=2048)
    quality: Literal["turbo", "full"] | None = None
    sound: bool | None = None
    speech: Literal["none", "quote", "lines"] | None = None
    smooth: bool | None = None
    action: Literal["calm", "eventful", "dramatic"] | None = None
    cuts: Literal["auto", "none", "several"] | None = None
    camera: Literal["auto", "follow", "still", "handheld"] | None = None
    music: Literal["none", "mood"] | None = None
    first_picture: Literal["existing", "new"] | None = None
    model: str | None = Field(None, max_length=500)
    steps: int | None = Field(None, ge=1, le=60)
    seed: int | None = Field(None, ge=0, lt=2**48)


class VideoBody(BaseModel):
    source: str | None = None  # the picture it starts on; empty: a video of the scene
    like: str | None = None  # an earlier video to make another of
    start: Literal["picture", "portraits", "text"] | None = None  # where a video of the scene starts
    prompt: str | None = None
    style: str | None = Field(None, max_length=40)  # for this one only; empty: the style of the story
    options: Options = Options()


# --- the prompt ---


def moment(turns: list[dict], turn_id: int | None) -> tuple[str, dict | None, dict | None]:
    """The end of what came before, what the player did, and what came of it."""
    index = next((i for i, t in enumerate(turns) if t["id"] == turn_id), len(turns) - 1)
    if index < 0:
        return "", None, None
    told = ("narrator", "opening")
    if turns[index]["kind"] in told:
        reply, did = index, index - 1 if index and turns[index - 1]["kind"] not in told else None
    else:
        did, reply = index, index + 1 if index + 1 < len(turns) and turns[index + 1]["kind"] in told else None
    first = min(i for i in (did, reply) if i is not None)
    before = next((t["text"] for t in reversed(turns[:first]) if t["kind"] in told), "")
    return before[-600:], turns[did] if did is not None else None, turns[reply] if reply is not None else None


def passage_of(story: dict, video: dict) -> tuple[str, list[dict]]:
    """The passage the video acts out, cause first, and the turns it is made of."""
    turns, turn_id = story["turns"], video["turn_id"]
    if video["kind"] == "character":  # the newest passage they are in
        card = (story["state"].get("characters") or {}).get(video["subject"])
        if video["subject"] != "player":
            person = Person(**card) if card else None
            turn_id = next((t["id"] for t in reversed(turns) if person and mentions(person, plain(t["text"]))), None)
            if turn_id is None:
                return "", []
    before, did, reply = moment(turns, turn_id)
    if not did and not reply:
        reply = {"kind": "opening", "text": story["opening"]} if story["opening"] else None
    parts = [f"Before that, only so that you understand it: …{before}" if before else "",
             f"What the player did: {did['text'][-1500:]}" if did else "",
             f"{'What came of it' if did else 'The passage'}: {reply['text'][-5000:]}" if reply else ""]
    return "\n".join(p for p in parts if p), [t for t in (did, reply) if t]


def describe(story: dict, video: dict, source: dict | None, people: list[dict], passage: str, lines: str) -> str:
    params, state = video["params"], story["state"]
    parts = [f"World: {setting(story)}", kind_of_world(story.get("atlas")), f"Tone: {story['tone']}"]
    if params["start"] == "picture":
        parts.append(f"The picture the video starts on: {source['prompt'][:1500]}" if source and source["prompt"] else "The video starts on a picture of the moment just before the event begins.")
    if people:
        parts.append("The people, and what to call them:")
        parts += [f'- "{p["label"]}" is {p["name"]}' + (", the player's character, who the passage may call \"you\"" if p["id"] == "player" else "") for p in people]
    if video["kind"] == "location":
        place = subject_of(story, "location", video["subject"])
        parts += [f"The place: {place['name']}. {place.get('looks') or place.get('description') or ''}", surroundings(place),
                  f"What goes on there: {place['happening']}" if place.get("happening") else "", PLACE]
    elif video["kind"] == "character":
        parts.append(f"Only {people[0]['label'] if people else 'this one person'} is in view; the others stay outside the picture. {people[0]['nature'] if people else ''}".strip())
        if passage:
            parts.append(passage)
        else:
            card = (state.get("characters") or {}).get(video["subject"]) or {}
            parts += [f"What they are: {card['role']}" if card.get("role") else "", PERSON]
    else:
        place = (state.get("locations") or {}).get(here(state)) or {}
        if place:
            parts += [f"Place here: {place['name']}. {place.get('looks') or place.get('description') or ''}", surroundings(place)]
        parts.append(passage)
    return "\n".join(p for p in (*parts, lines) if p)


# --- making them ---


FILES = {  # setting: where it is listed, what belongs to H3, and its name
    "model": ("models", r"minimax.*fl2va", "video model"),
    "reference_model": ("models", r"minimax.*ref2va", "model guided by portraits"),
    "turbo_lora": ("loras", r"fl2va?.*turbo", "turbo LoRA"),
    "reference_lora": ("loras", r"ref2va?.*turbo", "turbo LoRA"),  # no setting: there is only this one
    "sampler": ("samplers", r"^res_multistep$", "sampler"),
    "scheduler": ("schedulers", r"^simple$", "scheduler"),
    "text_encoder": ("text_encoders", r"minimax", "text encoder"),
    "video_vae": ("vaes", r"h3_video|video_vae", "video VAE"),
    "audio_vae": ("vaes", r"h3_audio|audio_vae", "audio VAE"),
    "smooth_model": ("smoothers", r"rife", "model for smoothing"),
}


def automatic(key: str, catalog: dict) -> str | None:
    """The file or name that "Automatic" stands for."""
    where, pattern, _ = FILES[key]
    return min((n for n in catalog[where] if re.search(pattern, n, re.IGNORECASE)), key=len, default=None)


def steps_of(lora: str | None, quality: str) -> int:
    in_name = re.search(r"(\d+)[ _-]?step", lora or "", re.IGNORECASE)
    return int(in_name[1]) if in_name else 8 if quality == "turbo" else 20


class Videos:
    def __init__(self, queue: ImageQueue, host: comfy.ComfyHost):
        self.queue, self.host = queue, host
        self.store, self.roles = queue.store, queue.roles
        self._began = 0.0  # when the current video took the graphics card
        self._expected: dict = {}
        queue.videos = self

    # --- what is asked for ---

    def draft(self, story_id: str, body: VideoBody) -> dict:
        """The video as it would be made, with every option filled in. Nothing is saved yet."""
        story, values = self.store.get_story(story_id), self.roles.values(story_id)
        params = {k: values[f"videos.{k}"] for k in OPTIONS}
        old = self.store.get_image(body.like) if body.like else None
        if old:
            if old["story_id"] != story_id or old["media"] != "video":
                raise NotFound("That video no longer exists.")
            params |= {k: old["params"][k] for k in OPTIONS if k in old["params"]}
        if style := body.style or (old["params"].get("style_id") if old else None):
            params["style_id"] = style
        chosen = body.options.model_dump(exclude_none=True)
        # Another one of the same video gets its model and steps, but a new seed.
        own = {k: v for k, v in ((old["params"].get("own") if old else None) or {}).items() if k != "seed"}
        params["own"] = own | {k: chosen.pop(k) for k in OWN if k in chosen}
        params |= chosen
        params["note"] = ""
        if old:
            kind, turn_id, subject = old["kind"], old["turn_id"], old["subject"]
            params |= {k: old["params"].get(k) for k in ("start", "source", "people")}
            if params["start"] == "picture" and not self._picture(params["source"]):
                raise Invalid("The picture that video started on is gone. Make a video from another picture.")
        elif body.source:
            picture = next((i for i in self.queue.of_story(story_id) if i["id"] == body.source), None)
            if not picture or picture["status"] != "done" or not self._picture(body.source):
                raise Invalid("Only a finished picture of this story can start a video.")
            kind, turn_id, subject = picture["kind"], picture["turn_id"], picture["subject"]
            wanted = {subject: ""} if kind == "character" else {} if kind == "location" else picture["params"].get("people") or None
            people = [] if kind == "location" else cast(story, {"kind": kind, "turn_id": turn_id, "params": {"people": wanted}})
            params |= {"start": "picture", "source": body.source, "people": {p["id"]: p["label"] for p in people}}
        else:
            kind, subject = "scene", None
            turn_id = story["turns"][-1]["id"] if story["turns"] else None
            people = cast(story, {"kind": "scene", "turn_id": turn_id})
            start = body.start or values["videos.scene_from"]
            if start == "portraits" and not any(self.queue.portrait_of(story_id, p["id"]) for p in people):
                start, params["note"] = "picture", "Nobody here has a portrait yet, so it starts on a picture of the scene."
            made = next((i for i in reversed(self.store.list_images(story_id)) if i["kind"] == "scene" and i["turn_id"] == turn_id and i["status"] == "done" and self._picture(i["id"])), None)
            params["has_picture"] = bool(made)
            use = made and start == "picture" and params["first_picture"] == "existing"
            params |= {"start": start, "source": made["id"] if use else None, "people": {p["id"]: p["label"] for p in people}}
            if params["source"]:
                params["people"] = made["params"].get("people") or params["people"]
        params["width"], params["height"] = self._dimensions(params, values)
        params["steps"] = self._steps(params, values)
        return {"story_id": story_id, "world_id": None, "kind": kind, "turn_id": turn_id, "subject": subject, "prompt": None, "params": params}

    @staticmethod
    def _steps(params: dict, values: Values) -> int:
        """As far as it is known before ComfyUI is asked."""
        own, turbo = params["own"].get("steps") or values["videos.steps"], params["quality"] == "turbo"
        return own or (4 if turbo and params.get("start") == "portraits" else 8 if turbo else 20)

    def _picture(self, image_id: str | None) -> Path | None:
        path = self.queue.path(image_id) if image_id else None
        return path if path and path.is_file() else None

    def _dimensions(self, params: dict, values: Values) -> tuple[int, int]:
        if params["shape"] == "custom":
            width, height = (round(params[k] / 32) * 32 for k in ("width", "height"))
            if width * height > comfy.MAX_PIXELS:
                raise Invalid(f"{width} × {height} is too large for MiniMax H3. It can make up to 1344 × 768, or another shape with as many pixels.")
            return width, height
        shape = comfy.SHAPES.get(params["shape"])
        if shape is None:
            file = self._picture(params.get("source")) if params.get("start") == "picture" else None
            size = picture_size(file.read_bytes()[:24]) if file else None
            width, height = size or (values["images.width"], values["images.height"])
            shape = min(max(width / height, 9 / 21), 21 / 9)
        return comfy.fit(shape, comfy.SIZES[params["size"]])

    def sketch(self, body: VideoBody, story_id: str | None) -> dict:
        """The size and the time it will take, for the player to see before anything is made."""
        if story_id:
            params = self.draft(story_id, body)["params"]
        else:
            values = self.roles.values()
            params = {k: values[f"videos.{k}"] for k in OPTIONS} | body.options.model_dump(exclude_none=True) | {"own": {}}
            params["width"], params["height"] = self._dimensions(params, values)
            params["steps"] = self._steps(params, values)
        frames = comfy.frames_for(params["seconds"])
        return {**{k: params[k] for k in OPTIONS}, "start": params.get("start"), "source": params.get("source"), "note": params.get("note", ""),
                "has_picture": params.get("has_picture", False), "own": params["own"], "steps": params["steps"],
                "real_seconds": round(frames / comfy.FPS, 1), **self.estimate(params)}

    async def suggest(self, story_id: str, body: VideoBody) -> str:
        return await self.write(self.draft(story_id, body))

    def add(self, story_id: str, body: VideoBody) -> dict:
        prompt = (body.prompt or "").strip()
        if UNSAFE.search(prompt):  # a video has no negative prompt that would keep it out
            raise Invalid("Videos are always non-explicit. Take the words about nudity or sexual content out of the prompt.")
        draft = self.draft(story_id, body)
        params = draft["params"]
        params.pop("has_picture", None)
        if params["start"] == "picture" and not params["source"]:
            picture = self.queue.add(story_id, "scene", draft["turn_id"], None, None, {"style_id": params.get("style_id"), "for_video": True, "first_moment": first_moment(prompt) if prompt else ""})
            params["source"], params["people"] = picture["id"], picture["params"].get("people") or params["people"]
        video = self.store.add_image(story_id, draft["kind"], draft["turn_id"], draft["subject"], prompt or None, media="video", params=params)
        self.queue.wake()
        return video

    async def finish_now(self, video_id: str) -> None:
        """It was stopped twice for replies. This time a reply waits for it."""
        video = self._video(video_id)
        if video["status"] != "queued":
            raise Invalid("That video isn't waiting.")
        self.store.update_image(video_id, params={**video["params"], "paused": False, "insist": True})
        self.queue.wake()

    def retry(self, video: dict) -> None:
        """Its picture is tried again too, if that was what failed."""
        source = video["params"].get("source")
        try:
            if source and self.store.get_image(source)["status"] in ("failed", "cancelled"):
                self.store.update_image(source, status="queued", error=None)
        except NotFound:
            pass
        self.store.update_image(video["id"], params={**video["params"], "stopped": 0, "paused": False})

    def _video(self, video_id: str) -> dict:
        video = self.store.get_image(video_id)
        if video["media"] != "video":
            raise NotFound("That video no longer exists.")
        return video

    # --- what the player sees meanwhile ---

    @staticmethod
    def _work(load: float) -> float:
        """How much work so many pixels are. Beyond ten seconds at 0.6 it grows faster than the video: 15 seconds at the highest size took about 15 minutes on a 4090."""
        return load * max(1, load / TEN_SECONDS) ** 1.2

    def estimate(self, params: dict) -> dict:
        """From earlier videos of the same quality, else from notes of the player's own H3 workflows: 90 s for 10 s at 0.6, and about 8 min at best quality."""
        load = comfy.frames_for(params["seconds"]) * params["width"] * params["height"]
        done = [i for i in self.store.finished_videos() if i["params"].get("quality") == params["quality"] and (i["params"].get("start") == "portraits") == (params.get("start") == "portraits") and i["seconds"] and i["params"].get("load")]
        usual = 20 if params["quality"] == "full" else 4 if params.get("start") == "portraits" else 8
        rates = [i["seconds"] / self._work(i["params"]["load"]) / (i["params"].get("steps") or usual) for i in done[-5:]]
        rate = statistics.median(rates) if rates else {"turbo": 90, "full": 480}[params["quality"]] / TEN_SECONDS / usual
        return {"estimate": max(5, round(rate * self._work(load) * (params.get("steps") or usual))), "measured": bool(rates)}

    def view(self, video: dict) -> dict:
        params, now = video["params"], self.queue._current == video["id"] and self._began > 0
        elapsed = time.monotonic() - self._began if now else 0
        shown = {k: v for k, v in params.items() if k in (*OPTIONS, "start", "source", "note", "paused", "model", "steps", "seed")}
        expected = self._expected if now else self.estimate(params) if video["status"] != "done" else {}
        return {**{k: v for k, v in video.items() if k != "params"}, "params": shown, "elapsed": round(elapsed), **expected,
                "progress": min(0.97, elapsed / expected["estimate"]) if now else 0,
                "holds": bool(now and self.holds(video))}

    def holds(self, video: dict) -> bool:
        """Does a reply wait until this video is done?"""
        return bool(video["params"].get("insist")) or self.roles.values(video["story_id"])["videos.when_busy"] == "finish"

    # --- the work ---

    def _people(self, story: dict, video: dict) -> list[dict]:
        if video["kind"] == "location":
            return []
        kept = video["params"].get("people") or {}
        people = cast(story, {"kind": "scene" if video["kind"] == "character" else video["kind"], "turn_id": video["turn_id"], "params": {"people": kept}}) if kept else []
        for p in people:
            card = (story["state"].get("characters") or {}).get(p["id"]) or {}
            p["nature"] = whole_sentences(card.get("personality") or "", 200)
        return people

    async def write(self, video: dict) -> str:
        story, params = self.store.get_story(video["story_id"]), video["params"]
        source = None
        if params.get("source"):
            try:
                source = self.store.get_image(params["source"])
            except NotFound:
                pass
        values = self.roles.values(video["story_id"])
        if UNSAFE.search(values["videos.extra"]):
            raise ImageError("Videos are always non-explicit. Take the words about nudity or sexual content out of “Always add to the prompt” under Settings, Videos.")
        people, seconds, wish = self._people(story, video), params["seconds"], lambda k: params.get(k) or values[f"videos.{k}"]  # older videos don't have every option
        passage, turns = passage_of(story, video) if video["kind"] != "location" else ("", [])
        speech, music = params["speech"] if params["sound"] else "none", params["sound"] and wish("music") == "mood"
        lines = spoken(turns, words_for(seconds)) if speech != "none" and people else []
        cuts = cuts_for(seconds, wish("cuts"), params["start"] == "picture")
        beats = beats_for(seconds, wish("action"))
        system = "\n".join([
            WRITER.format(seconds=seconds, beats=beats, camera=CAMERA[wish("camera")]), *([FROM_PICTURE] if params["start"] == "picture" else []),
            *([LINES.format(some=SOME[speech], words=words_for(seconds))] if lines else []), *([CUTS.format(cuts=cuts)] if cuts else []), *([MUSIC] if music else [])])
        user = describe(story, video, source, people, passage, listed(lines, next((p["label"] for p in people if p["id"] == "player"), "")))
        asked = shape(beats, bool(lines), bool(cuts), music)
        answer = await self.roles.ask(video["story_id"], system, user, asked, 1200)
        if note := too_still(answer):
            try:
                again = await self.roles.ask(video["story_id"], system, f"{user}\n\n{note}", asked, 1200)
                answer = min(answer, again, key=lambda a: len(dull(a)) / len(a.beats))
            except StructuredError:
                pass  # the first one makes a video all the same
        if params["start"] == "picture" and params.get("source"):  # it goes on looking as the picture does, whatever is picked now
            style = (self.store.get_image(params["source"])["params"].get("style") or {}).get("video", "")
        else:
            style = self.queue.style_of(video, values)["video"]
        return assemble(answer, people, lines, seconds=seconds, style=style, extra=values["videos.extra"], looks=params["start"] != "picture", cuts=cuts,
                        most_lines=1 if speech == "quote" else 99, music=music, atlas=story.get("atlas"))

    def _full_prompt(self, video: dict, guided: list[dict]) -> str:
        """What H3 is told about the pictures it gets."""
        if video["params"]["start"] == "picture":
            return f"For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n{video['prompt']}"
        if guided:
            return " ".join(f"<Picture {n}> is {p['label']}; " + ("keep only the face and hair from there. The clothes are other ones: those described below." if p.get("dressed_anew") else "keep the face, hair and clothes from there.") for n, p in enumerate(guided, 1)) + f"\n\n{video['prompt']}"
        return video["prompt"]

    def _choose(self, values: Values, params: dict, portraits: bool, catalog: dict) -> dict:
        """The files and numbers for the job: what the settings name, else what belongs to H3."""
        def named(key: str) -> str:
            where, _, what = FILES[key]
            chosen = values[f"videos.{key}"] if key != "reference_lora" else None
            if chosen and chosen not in catalog[where]:
                raise ImageError(f"“{chosen}” is not installed any more. Pick another {what} under Settings, Videos.")
            if not (found := chosen or automatic(key, catalog)):
                raise ImageError(f"ComfyUI shows no {what} for MiniMax H3. Choose one under Settings, Videos.")
            return found

        own = params.get("own") or {}
        values = values.but({f"videos.{'reference_model' if portraits and k == 'model' else k}": v for k, v in own.items()})
        lora = None
        if params["quality"] == "turbo" and values["videos.turbo_lora"] != "none":
            # The one chosen in the settings is for videos that start on a picture; the model for portraits needs its own.
            lora = named("reference_lora" if portraits else "turbo_lora")
        more = values["videos.lora"]
        if more and more not in catalog["extra_loras"]:
            raise ImageError(f"The LoRA “{more}” can't be used. Pick another, or none, under Settings, Videos.")
        return {
            "model": named("reference_model" if portraits else "model"),
            "turbo_lora": lora, "turbo_strength": values["videos.turbo_strength"], "lora": more, "lora_strength": values["videos.lora_strength"],
            "steps": values["videos.steps"] or steps_of(lora, params["quality"]),
            **{k: named(k) for k in ("sampler", "scheduler", "text_encoder", "video_vae", "audio_vae")},
            "smooth": named("smooth_model") if params["smooth"] else None,
        }

    async def lists(self) -> dict:
        """What the menus offer, from ComfyUI or from its folders, and what "Automatic" stands for."""
        values = self.roles.values()
        maker = await self.host.current(values)
        catalog = await maker.catalog() if maker else await asyncio.to_thread(comfy.on_disk, self.host.places.fill(values["videos.comfy_folder"]))
        found = {}
        if catalog:
            found = {f"videos.{k}": automatic(k, catalog) for k in FILES if k != "reference_lora"}
            turbo = values["videos.quality"] == "turbo" and values["videos.turbo_lora"] != "none"
            found["videos.steps"] = steps_of((values["videos.turbo_lora"] or found["videos.turbo_lora"]) if turbo else None, values["videos.quality"])
        return {"running": maker is not None, "certain": maker is not None or not values["videos.comfy_url"], "catalog": catalog, "automatic": found}

    async def make(self, video: dict) -> None:
        queue, story_id = self.queue, video["story_id"]
        self._began = 0.0
        values, params = self.roles.values(story_id), video["params"]
        first = None
        if params["start"] == "picture":
            first = self._picture(params["source"])
            if not first:
                raise ImageError("The picture it was to start on couldn't be made or was deleted. Try again, or make a video from another picture.")
            params["width"], params["height"] = self._dimensions(params, values)
        if not video["prompt"]:
            self.store.update_image(video["id"], status="writing")
            await queue._story_pause()
            work = asyncio.create_task(self.write(video))
            await queue._wait(work)
            video["prompt"] = work.result()
            self.store.update_image(video["id"], prompt=video["prompt"])
        await queue._write_waiting(video)
        self.store.update_image(video["id"], status="starting")
        try:
            maker = await self.host.ready(values, lambda: bool(queue._stop_reason))
            for job in await maker.jobs():
                if not self.host.owns(maker):
                    raise ImageError("Your ComfyUI is busy with something else. Try again when it is done.")
                await maker.cancel(job)  # left from a time the app ended in the middle
            guided = []
            if params["start"] == "portraits":
                people = self._people(self.store.get_story(story_id), video)
                guided = [(p, file) for p in people if (file := queue.portrait_of(story_id, p["id"]))][:9]
                for person, file in guided:
                    person["dressed_anew"] = queue.dressed_anew(story_id, person, file)
            chosen = self._choose(values, params, bool(guided), await maker.catalog())
            pictures = [first] if first else [file for _, file in guided]
            uploads = [await maker.upload(f"{video['id']}-{n}.png", file.read_bytes()) for n, file in enumerate(pictures)]
            seed = next((s for s in ((params.get("own") or {}).get("seed"), values["videos.seed"]) if s is not None), None)
            seed = random.randrange(2**48) if seed is None else seed
            job = comfy.graph(
                prompt=self._full_prompt(video, [p for p, _ in guided]), width=params["width"], height=params["height"], seconds=params["seconds"],
                seed=seed, prefix=f"storyteller/{video['id']}", sound=params["sound"],
                first_frame=uploads[0] if first else None, portraits=uploads if guided else [], **chosen)
            await queue._story_pause()
            queue.card.take()
            work = asyncio.create_task(self._clear_card(maker, values))
            await queue._wait(work)
            before = work.result()
            params |= {"model": chosen["model"], "steps": chosen["steps"], "seed": seed, "load": comfy.frames_for(params["seconds"]) * params["width"] * params["height"]}
            self._expected = self.estimate(params)
            self._began = time.monotonic()
            self.store.update_image(video["id"], status="drawing", params=params)
            data, file = await self._run(maker, job, before)
            seconds = round(time.monotonic() - self._began, 1)
            queue.folder.mkdir(parents=True, exist_ok=True)
            queue.path(video["id"], "video").write_bytes(data)
            if self.host.owns(maker):
                self.host.tidy(file, uploads)
            params["finished"] = time.time()
            self.store.update_image(video["id"], status="done", error=None, seconds=seconds, params=params)
        finally:
            self._began = 0.0
            if not queue._closing:
                self.host.rest()

    async def _clear_card(self, maker: comfy.ComfyUI, values: Values) -> int | None:
        """The story model and a picture's model leave first. Two large models at once can crash the graphics driver."""
        try:
            forge = await self.queue.host.current(values)
        except ImageError:
            forge = None
        held = await forge.memory() if forge else None
        if held and held[0] >= SMALL:
            await forge.unload()
            held = await forge.memory()
            if held and held[0] >= SMALL:
                raise ImageError("Forge is still using the graphics card. Try again when it is done.")
        await self.queue._clear_card(maker)
        memory = await maker.memory()
        if memory and memory[0] + memory[1] < NEEDED:
            raise ImageError(f"Only {memory[1] / 1e9:.0f} GB of the graphics card's memory is free. Close whatever else uses it, and try again.")
        return memory[1] if memory else None

    async def _run(self, maker: comfy.ComfyUI, job: dict, before: int | None) -> tuple[bytes, dict]:
        job_id = str(uuid.uuid4())
        work = asyncio.create_task(maker.run(job, job_id))
        try:
            while not work.done():
                await asyncio.wait({work}, timeout=0.5)
                if self.queue._stop_reason and not work.done():
                    await maker.cancel(job_id)
                    await asyncio.wait({work}, timeout=10)
                    raise Stopped
            return work.result()
        finally:
            ended = work.done()
            if not ended:
                work.cancel()
                await maker.cancel(job_id)
            if self.queue._closing:
                pass  # the program ends with the app
            elif self.host.owns(maker):
                # The story never waits long for the card: a copy that doesn't let go is ended.
                if not ended or not await released(maker, before):
                    log.warning("ComfyUI didn't give the graphics card back, so it is closed")
                    await self.host.shut_down()
            elif not await maker_jobs(maker):
                await released(maker, before)


async def maker_jobs(maker: comfy.ComfyUI) -> bool:
    """Is the player's own ComfyUI at work? Then its models stay."""
    try:
        return bool(await maker.jobs())
    except ImageError:
        return True


released = comfy.released
