"""Reads replies aloud with natural voices: IndexTTS-2 in a ComfyUI of its own, sentence by sentence.

A voice is a sound of about ten seconds that the model imitates. The app keeps them in `voices`, beside the database.
What was read stays in `speech` for a while, so listening again needs no graphics card."""
import asyncio
import hashlib
import json
import logging
import random
import re
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import comfy
from .images import SMALL, ImageError
from .speech import MOODS, QUOTE
from .store import Invalid, NotFound
from .world import Person, world_of

log = logging.getLogger("storyteller.voices")

ROOM = 400 * 1024 * 1024  # for what was read; the oldest goes first
AHEAD = 3  # sentences made before they are needed, while the story model stays loaded
LONGEST = 200  # characters of one piece
BOTH_COPIES = 16 * 10**9  # free on the card, for two copies of about 7 GB
READY = (  # the narrators to begin with
    ("Warm woman", "woman", "A woman in her forties with a warm, low voice, a calm storyteller, clear and natural pacing, neutral English accent."),
    ("Dark woman", "woman", "A woman in her fifties with a deep, slightly husky voice, dramatic and measured, British accent."),
    ("Lively woman", "woman", "A young woman in her twenties with a bright, lively voice, curious and expressive, clear and natural pacing."),
    ("Warm man", "man", "A man in his forties with a warm, low voice, a calm storyteller, clear and natural pacing, neutral English accent."),
    ("Dark man", "man", "An older man with a very deep, gravelly voice, dramatic and measured, British accent."),
    ("Lively man", "man", "A young man in his twenties with a bright, lively voice, curious and expressive, clear and natural pacing."),
)
SAMPLE = "The harbour is quiet this morning. I walked down past the old boats, bought some bread, and sat by the water until the bells rang nine."


# --- what is read ---


def split(text: str, speakers: dict[str, str], moods: dict[str, str]) -> list[dict]:
    """Sentences in order, each with whoever says it ("" for the narrator). Very short ones go together with the next of the same speaker."""
    out: list[dict] = []

    def add(piece: str, who: str, mood: str, quote: bool) -> None:
        for n, block in enumerate(re.split(r"\n+", piece.replace("*", ""))):
            for sentence in re.findall(r"[^.!?…]+(?:[.!?…]+[\"”»)]*|$)|[.!?…]+", block):
                rest = " ".join(re.sub(r'["“”„«»]', "", sentence).replace("[", "(").replace("]", ")").split())  # square brackets change the voice there
                new = n > 0
                while rest:
                    at = len(rest) if len(rest) <= LONGEST else max(rest.rfind(", ", 40, LONGEST) + 1, rest.rfind(" ", 40, LONGEST), 0) or LONGEST
                    part, rest = rest[:at].strip(), rest[at:].strip()
                    if not re.search(r"\w", part):
                        continue
                    last = out[-1] if out else None
                    if last and not new and (last["who"], last["mood"], last["quote"]) == (who, mood, quote) and len(last["text"]) < 25 and len(last["text"]) + len(part) < LONGEST:
                        last["text"] += " " + part
                    else:
                        out.append({"text": part, "who": who, "mood": mood, "quote": quote, "new": new or not out})
                    new = False

    start = 0
    for i, m in enumerate(QUOTE.finditer(text), 1):
        add(text[start:m.start()], "", "", False)
        add(m[0], speakers.get(str(i), ""), moods.get(str(i), ""), True)
        start = m.end()
    add(text[start:], "", "", False)
    return out


# --- the jobs ---


def _node(kind: str, **inputs) -> dict:
    return {"class_type": kind, "inputs": inputs}


def line(text: str, sample: str, mood: str, strength: float, seed: int, beams: int = 1) -> dict:
    """One piece, said like the uploaded sample. The sample is made quieter: strong feelings distort otherwise, and the player makes up for it."""
    g = {
        "engine": _node("IndexTTSEngineNode", model_path="IndexTTS-2", device="auto", emotion_alpha=1.0, use_random=False, max_text_tokens_per_segment=120, interval_silence=200,
                        temperature=0.8, top_p=0.8, top_k=31, do_sample=True, length_penalty=0.0, num_beams=beams, repetition_penalty=10.0, max_mel_tokens=1500, use_fp16=True,
                        use_deepspeed=False, use_cuda_kernel="auto", use_torch_compile=False, use_accel=False, stream_return=False, more_segment_before=0, low_vram=False,
                        language="English", duration_factor=1.0, text_normalization=True),
        "sample": _node("LoadAudio", audio=sample),
        "quieter": _node("AudioAdjustVolume", audio=["sample", 0], volume=-10),
        "say": _node("UnifiedTTSTextNode", TTS_engine=["engine", 0], text=text, narrator_voice="none", seed=seed, opt_narrator=["quieter", 0], enable_chunking=True,
                     max_chars_per_chunk=400, chunk_combination_method="auto", silence_between_chunks_ms=100, enable_audio_cache=True, batch_size=0),
        "save": _node("PreviewAudio", audio=["say", 0]),
    }
    if mood in MOODS and strength > 0:
        g["mood"] = _node("IndexTTSEmotionOptionsNode", **{m.capitalize(): strength if m == mood else 0.0 for m in MOODS})
        g["engine"]["inputs"]["emotion_control"] = ["mood", 0]
    return g


def invent(about: str, seed: int) -> dict:
    """A new voice from a description."""
    return {
        "engine": _node("Qwen3TTSEngineNode", model_variant="Voice Design - 1.7B VoiceDesign", device="auto", voice_preset="None (Zero-shot / Custom)", language="English", instruct="",
                        top_k=50, top_p=1.0, temperature=0.9, repetition_penalty=1.05, max_new_tokens=2048, dtype="auto", attn_implementation="auto", x_vector_only_mode=False,
                        use_torch_compile=False, use_cuda_graphs=False, compile_mode="default", asr_use_forced_aligner=True, asr_translate_target_language="English",
                        asr_translate_instruction_override="Translate the speech from {source_language} into {target_language} text. Return only the translated text.",
                        runtime_mode="⚠️ Shared Runtime"),
        "design": _node("UnifiedVoiceDesignerNode", TTS_engine=["engine", 0], reference_text=SAMPLE, seed=seed, voice_instruction=about),
        "save": _node("PreviewAudio", audio=["design", 1]),
    }


def kind_of(sex: str) -> str:
    return "woman" if re.match(r"\s*(f|w|she|girl)", sex, re.I) else "man" if re.match(r"\s*(m|he\b|he/|boy)", sex, re.I) else ""


def described(person: Person) -> str:
    """The voice of somebody, from what their card says. The sample lines of the way of speaking are left out: they are words, not a voice."""
    who = {"woman": "woman", "man": "man"}.get(kind_of(person.sex), "person")
    manner = re.sub(r"\s+", " ", QUOTE.sub("", person.speech)).strip(" .:;,")
    parts = [f"A {who}" + (f", {person.age} years old" if person.age else "") + (f", {person.race}" if person.race and person.race.lower() != "human" else ""),
             person.role, person.personality[:200].strip(" ."), manner[:200], "Clear and natural pacing"]
    return ". ".join(p for p in parts if p) + "."


def sound(data: bytes) -> str:
    """The media type, or "" when it is no sound the app can use."""
    if data[:4] == b"fLaC":
        return "audio/flac"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:3] == b"ID3" or len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0:
        return "audio/mpeg"
    return ""


class VoiceHost(comfy.ComfyHost):
    """The app's own copy for voices, beside the one for videos."""

    IDLE = 1800  # it takes half a minute to start, and a minute with its first sentence
    PART, PAGE, PORT, PATIENT, FILES = "voices", "Voices", 7863, False, "comfy-voices"  # one processor core sets the speed, so it isn't held back
    NONE = "Natural voices need a ComfyUI with TTS-Audio-Suite and IndexTTS-2. Give its folder under Settings, Voices, or read with the Windows voices."
    FAST = True  # voice_addon: 0.6 seconds of work for a second of quick speech instead of 1.7 (measured 2026-12-30)

    def more(self) -> list[str]:
        if not self.FAST:
            return ["--whitelist-custom-nodes", "TTS-Audio-Suite"]
        paths = self.data / "paths.yaml"
        self.data.mkdir(parents=True, exist_ok=True)
        paths.write_text(f"storyteller:\n  custom_nodes: {(Path(__file__).parent / 'voice_addon').as_posix()}\n", encoding="utf-8")
        return ["--whitelist-custom-nodes", "TTS-Audio-Suite", "fast_voice", "--disable-cuda-malloc", "--extra-model-paths-config", str(paths.resolve())]


class SecondHost(VoiceHost):
    """Makes every other sentence when they are made carefully. One copy needs about 1.7 seconds for a second of such speech and leaves the card mostly idle."""

    PORT, FILES = 7864, "comfy-voices-2"


class Reading:
    """One reply that is being read. Pieces are made in order, and each request waits for its own."""

    def __init__(self, story_id: str, turn_id: int, parts: list[dict]):
        self.id, self.story_id, self.turn_id, self.parts = uuid.uuid4().hex, story_id, turn_id, parts
        self.heard = 0  # the furthest piece asked for
        self.error = ""
        self.over = False
        self.news = asyncio.Condition()

    async def tell(self) -> None:
        async with self.news:
            self.news.notify_all()


class Voices:
    def doing(self) -> str:
        return "Making a voice" if self.making else "" if self._idle.is_set() else "Reading aloud"

    def __init__(self, store, roles, llm, generator, queue, host: VoiceHost, second: VoiceHost, folder: Path, spoken: Path):
        self.store, self.roles, self.llm, self.generator, self.queue, self.host, self.second = store, roles, llm, generator, queue, host, second
        self.folder, self.spoken = folder, spoken
        self.reading: Reading | None = None
        self.making: dict | None = None  # the voice that is being invented
        self.problem = ""  # why the last one couldn't be
        self._waiting: list[dict] = []  # voices to invent
        self._task: asyncio.Task | None = None
        self._inventing: asyncio.Task | None = None
        self._idle = asyncio.Event()  # no sentence is being made
        self._idle.set()
        self._jobs = 0
        self._way = asyncio.Event()  # cleared while the narrator wants the card
        self._way.set()
        self._sent: dict[tuple[str, str], str] = {}  # samples ComfyUI has already
        self._warming: asyncio.Task | None = None
        self._has_card = False
        queue.voices = self

    # --- the voices there are ---

    def all(self) -> list[dict]:
        out = []
        for file in self.folder.glob("*.json"):
            try:
                voice = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if self.file(voice["id"]).is_file():
                out.append(voice)
        return sorted(out, key=lambda v: (bool(v.get("person")), v["made"]))

    def file(self, id_: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", id_):
            raise NotFound("That voice no longer exists.")
        return self.folder / f"{id_}.sound"

    def add(self, name: str, kind: str, about: str, data: bytes, person: str = "") -> dict:
        if not sound(data):
            raise Invalid("That isn't a sound the app can use. Take a WAV, FLAC, MP3 or OGG file.")
        self.folder.mkdir(parents=True, exist_ok=True)
        old = next((v for v in self.all() if person and v.get("person") == person), None)
        voice = {"id": uuid.uuid4().hex, "name": name, "kind": kind, "about": about, "person": person, "made": time.time()}
        self.file(voice["id"]).write_bytes(data)
        (self.folder / f"{voice['id']}.json").write_text(json.dumps(voice, ensure_ascii=False), encoding="utf-8")
        if old:  # somebody has one voice; the new one takes its place
            self.remove(old["id"])
        return voice

    def remove(self, id_: str) -> None:
        self.file(id_).unlink(missing_ok=True)
        (self.folder / f"{id_}.json").unlink(missing_ok=True)

    def narrator(self, values, voices: list[dict]) -> dict:
        ready = [v for v in voices if not v.get("person")]
        wanted = values["voices.narrator"]
        found = next((v for v in voices if v["id"] == wanted), None) or next((v for v in ready if v["kind"] == wanted), None) or next(iter(ready), None)
        if not found:
            raise Invalid("There is no natural voice for the narrator yet. Make one under Settings, Voices, or read with the Windows voices.")
        return found

    def voice_of(self, story_id: str, who: str, sex: str, chosen: str, voices: list[dict], narrator: dict) -> dict:
        """The one chosen on the card, the one made for them, or always the same ready one that fits."""
        if found := next((v for v in voices if v["id"] == chosen), None) or next((v for v in voices if v.get("person") == f"{story_id}:{who}"), None):
            return found
        others = [v for v in voices if not v.get("person") and v is not narrator]
        fit = [v for v in others if v["kind"] == kind_of(sex)] if kind_of(sex) else others
        return fit[sum(map(ord, who)) % len(fit)] if fit else narrator if not others or narrator["kind"] == kind_of(sex) else others[sum(map(ord, who)) % len(others)]

    # --- reading ---

    def parts(self, story: dict, turn_id: int) -> list[dict]:
        turn = self.store._turn(story, turn_id)
        meta = (turn["versions"][turn["active_version"]]["meta"] or {}) if turn["versions"] else {}
        values, voices = self.roles.values(story["id"]), self.all()
        narrator, world = self.narrator(values, voices), world_of(story)
        own: dict[str, tuple] = {"player": (world.player.pronouns, world.player.voice)}
        for key, p in world.characters.items():
            own |= {k: (p.sex, p.voice) for k in (key, *p.merged)}
        out = []
        for part in split(turn["text"], meta.get("speakers") or {}, (meta.get("moods") or {}) if values["voices.emotion"] else {}):
            if values["voices.what"] != "all" and part["quote"] != (values["voices.what"] == "speech"):
                continue
            speaks = values["interface.read_people"] and part["who"] in own
            voice = self.voice_of(story["id"], part["who"], *own[part["who"]], voices, narrator) if speaks else narrator
            strength = values["voices.strength"] if part["mood"] else 0.0
            key = hashlib.sha256(json.dumps([part["text"], voice["id"], part["mood"], strength, *(["careful"] if values["voices.care"] == "careful" else [])]).encode()).hexdigest()[:32]
            out.append({**part, "voice": voice["id"], "strength": strength, "key": key})
        return out

    async def read(self, story_id: str, turn_id: int) -> dict:
        await self.stop()
        if self._inventing and not self._inventing.done():  # it goes on once this is read
            self._inventing.cancel()
            await asyncio.wait({self._inventing})
        reading = Reading(story_id, turn_id, self.parts(self.store.get_story(story_id), turn_id))
        self.reading = reading
        self._task = asyncio.create_task(self._read(reading))
        return {"id": reading.id, "parts": [{k: p[k] for k in ("text", "who", "new", "key")} for p in reading.parts]}

    def heard(self, key: str) -> Path:
        return self.spoken / f"{key}.sound"

    async def piece(self, reading_id: str, number: int) -> Path:
        reading = self.reading
        if not reading or reading.id != reading_id or not 0 <= number < len(reading.parts):
            raise NotFound("The reading was stopped.")
        file = self.heard(reading.parts[number]["key"])
        reading.heard = max(reading.heard, number)
        await reading.tell()
        async with reading.news:
            await reading.news.wait_for(lambda: file.is_file() or reading.over)
        if not file.is_file():
            if reading.error:
                raise ImageError(reading.error)
            raise NotFound("The reading was stopped.")
        return file

    async def stop(self) -> None:
        reading, self.reading = self.reading, None
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})
        if reading:
            reading.over = True
            await reading.tell()

    @staticmethod
    def _two(values) -> bool:
        """Quick sentences come faster than they are heard, so one copy is enough for them."""
        return values["voices.two"] and values["voices.care"] == "careful"

    async def _read(self, reading: Reading) -> None:
        try:
            missing = [i for i, p in enumerate(reading.parts) if not self.heard(p["key"]).is_file()]
            if missing:
                values = self.roles.values(reading.story_id)
                turns = values["voices.card"] == "turns"

                async def work(maker) -> None:
                    while missing:
                        i = missing.pop(0)
                        if not turns:
                            async with reading.news:
                                await reading.news.wait_for(lambda: i <= reading.heard + AHEAD)
                        part = reading.parts[i]
                        if not self.heard(part["key"]).is_file():
                            data = await self._say(maker, part, values["voices.care"])
                            self.spoken.mkdir(parents=True, exist_ok=True)
                            half = self.heard(part["key"]).with_suffix(".part")
                            half.write_bytes(data)
                            half.replace(self.heard(part["key"]))
                        await reading.tell()
                await self._on_card(values, reading.story_id, work, pair=len(missing) > 1)
                self._tidy()
        except (ImageError, Invalid, NotFound) as exc:
            reading.error = str(exc)
        except Exception as exc:
            log.exception("Reading aloud failed")
            reading.error = f"Something went wrong: {exc}"
        finally:
            reading.over = True
            if not (task := asyncio.current_task()) or not task.cancelling():
                await reading.tell()
                self._go_on()

    async def _say(self, maker: comfy.ComfyUI, part: dict, care: str) -> bytes:
        sent = (maker.url, part["voice"])
        if sent not in self._sent:
            self._sent[sent] = await maker.upload(f"voice-{part['voice']}.{'wav' if sound(self.file(part['voice']).read_bytes()) == 'audio/wav' else 'flac'}", self.file(part["voice"]).read_bytes())
        return await self._run(maker, line(part["text"], self._sent[sent], part["mood"], part["strength"], int(part["key"][:8], 16), 3 if care == "careful" else 1), "speech")

    async def _run(self, maker: comfy.ComfyUI, job: dict, what: str) -> bytes:
        if not self._has_card:
            await self.queue.card.free()  # a picture may have taken the card between two sentences
        job_id = str(uuid.uuid4())
        self._jobs += 1
        self._idle.clear()
        try:
            files = ((await maker.outputs(job, job_id, what, 0.1)).get("save") or {}).get("audio") or []
        except asyncio.CancelledError:
            await asyncio.shield(self._end(maker, job_id))
            raise
        finally:
            self._jobs -= 1
            if not self._jobs:
                self._idle.set()
        if not files:
            raise ImageError("ComfyUI returned no sound.")
        response = await maker.fetch(files[0])
        if not response.is_success or not sound(response.content):
            raise ImageError("ComfyUI returned something that isn't a sound.")
        return response.content

    @staticmethod
    async def _end(maker: comfy.ComfyUI, job_id: str) -> None:
        """Its memory is only free once it has really stopped."""
        await maker.cancel(job_id)
        for _ in range(60):
            try:
                if job_id not in await maker.jobs():
                    return
            except ImageError:
                return
            await asyncio.sleep(0.25)

    # --- the graphics card ---

    async def _on_card(self, values, story_id: str | None, work, pair: bool = False) -> None:
        """Has the voice model ready for `work`, twice if there is enough to do. Taking turns, the story model leaves first and comes back afterwards."""
        turns, queue = values["voices.card"] == "turns", self.queue
        try:
            maker = await self.host.ready(values, lambda: False)
            if not self.host.owns(maker) and await maker.jobs():
                raise ImageError("Your ComfyUI is busy with something else. Try again when it is done.")
            self._sent.clear()  # it may have been started anew
            makers = [maker]
            if pair and turns and self._two(values) and self.host.owns(maker):
                try:
                    makers.append(await self.second.ready(values, lambda: False))
                except ImageError as exc:
                    log.warning("The second copy for voices didn't start: %s", exc)
            while turns:  # the reply, and a picture that is being made, come first
                await self._way.wait()
                await self.generator.idle.wait()
                if self._way.is_set() and not queue._current and not queue.reserved and not queue.card.drawing:
                    break
                await asyncio.sleep(0.2)
            away = False
            if turns:
                queue.reserved = self._has_card = True
                queue.card.take()
            try:
                if turns:
                    for story in list(self.generator.cards._tasks):  # what is prepared while the player reads waits for the reading, not the other way round
                        await self.generator.cards.pause(story)
                        self.generator.resume_cards(story)
                    await queue.card.quiet()
                    away = bool(await self.llm.loaded())
                    await self._forge_leaves(values)
                    await self.llm.unload_all()
                if len(makers) > 1 and not await self._room(maker):
                    makers.pop()  # something else has part of the card
                jobs = [asyncio.create_task(work(m)) for m in makers]
                try:
                    await asyncio.gather(*jobs)
                finally:
                    for job in jobs:
                        job.cancel()
                    await asyncio.wait(jobs)
            finally:
                if turns:
                    await asyncio.shield(self._give_back(makers, story_id if away else None))
        finally:
            self.host.rest()
            self.second.rest()

    @staticmethod
    async def _room(maker: comfy.ComfyUI) -> bool:
        """Is there room for two? Windows gives memory back a moment after a program has ended."""
        before = -1
        for _ in range(20):
            memory = await maker.memory()
            if not memory or memory[1] >= BOTH_COPIES:
                return bool(memory)
            if before >= 0 and memory[1] - before < 100_000_000:
                return False
            before = memory[1]
            await asyncio.sleep(0.5)
        return False

    async def _give_back(self, makers: list[comfy.ComfyUI], story_id: str | None) -> None:
        async def one(maker: comfy.ComfyUI) -> None:
            host = next((h for h in (self.host, self.second) if h.owns(maker)), None)
            if not await comfy.released(maker, None) and host:
                log.warning("ComfyUI didn't give the graphics card back, so it is closed")
                await host.shut_down()
        try:
            await asyncio.gather(*(one(m) for m in makers))
        finally:
            self._has_card = self.queue.reserved = False
            self.queue.card.give_back()
            self.queue.wake()
        if story_id and self._way.is_set():
            self.generator.get_ready(story_id)

    async def _forge_leaves(self, values) -> None:
        try:
            forge = await self.queue.host.current(values)
        except ImageError:
            return
        held = await forge.memory() if forge else None
        if held and held[0] >= SMALL:
            await forge.unload()

    async def give_way(self) -> None:
        """The narrator wants to write. What was made so far can still be heard."""
        self._way.clear()
        try:
            if self._has_card:
                for task in (self._task, self._inventing):
                    if task and not task.done():
                        task.cancel()
                        await asyncio.wait({task})
                if self.reading:
                    await self.reading.tell()
        finally:
            self._way.set()

    async def leave(self) -> None:
        """A picture or a video needs the whole card."""
        if self._has_card or not self.host.running:
            return
        await self._idle.wait()
        if maker := await self.host.current(self.roles.values(None)):
            await comfy.released(maker, None)

    def warm_up(self, story_id: str) -> None:
        """The program starts while the reply is being written. It takes no graphics memory before its first sentence."""
        values = self.roles.values(story_id)
        if values["voices.engine"] != "natural" or not values["interface.read_new"] or not values["voices.comfy_folder"] or values["voices.comfy_url"] or self._warming and not self._warming.done():
            return

        async def start(host) -> None:
            try:
                await host.ready(values, lambda: False)
                host.rest()
            except ImageError as exc:
                log.warning("The program for voices didn't start: %s", exc)  # reading says it to the player

        async def both() -> None:
            await start(self.host)
            if values["voices.card"] == "turns" and self._two(values) and self.host.running:
                await start(self.second)
        self._warming = asyncio.create_task(both())

    # --- new voices ---

    def ask_for(self, name: str, kind: str, about: str, person: str = "", wait: float = 0) -> None:
        if person and any(w["person"] == person for w in [*self._waiting, *([self.making] if self.making else [])]):
            return
        self.problem = ""
        self._waiting.append({"name": name, "kind": kind, "about": about, "person": person})
        self._go_on(wait)

    def _go_on(self, wait: float = 0) -> None:
        if self._waiting and (not self._inventing or self._inventing.done()):
            self._inventing = asyncio.create_task(self._invent(wait))

    async def _invent(self, wait: float) -> None:
        async def work(maker) -> None:
            while self._waiting:
                self.making = wanted = self._waiting[0]
                data = await self._run(maker, invent(wanted["about"], random.randrange(2**31)), "voice")
                self.add(data=data, **wanted)
                self._waiting.pop(0)
        try:
            await asyncio.sleep(wait)  # the page asks for the reading only now
            if self._task and not self._task.done():
                await asyncio.wait({self._task})  # what is being read comes first
            await self._on_card(self.roles.values(None), self.queue._last_story, work)
        except (ImageError, Invalid) as exc:
            self.problem = str(exc)
            self._waiting.clear()
        except Exception as exc:
            log.exception("Making a voice failed")
            self.problem = f"Something went wrong: {exc}"
            self._waiting.clear()
        finally:
            self.making = None

    def after_reply(self, story_id: str) -> None:
        """Whoever speaks for the first time gets a voice of their own. It is made once nothing is being read."""
        values = self.roles.values(story_id)
        if values["voices.engine"] == "natural" and values["voices.make"] and values["interface.read_people"] and values["interface.read_new"]:
            story = self.store.get_story(story_id)
            turn = story["turns"][-1] if story["turns"] else None
            meta = (turn["versions"][turn["active_version"]]["meta"] or {}) if turn and turn["versions"] else {}
            world, have = world_of(story), {v.get("person") for v in self.all()}
            for who in dict.fromkeys((meta.get("speakers") or {}).values()):
                person = world.characters.get(who)
                if person and not person.voice and person.card != "pending" and f"{story_id}:{who}" not in have:
                    self.ask_for(person.name, kind_of(person.sex), described(person), f"{story_id}:{who}", 4)
        self._go_on(4)  # one the narrator interrupted

    # --- housekeeping ---

    def _tidy(self) -> None:
        files = sorted(((f.stat().st_mtime, f.stat().st_size, f) for f in self.spoken.glob("*.sound")), reverse=True)
        used, now = 0, {p["key"] for p in self.reading.parts} if self.reading else set()
        for _, size, file in files:
            used += size
            if used > ROOM and file.stem not in now:
                file.unlink(missing_ok=True)

    def forget_story(self, story_id: str) -> None:
        for voice in self.all():
            if (voice.get("person") or "").startswith(f"{story_id}:"):
                self.remove(voice["id"])

    async def quiet(self) -> None:
        self._waiting.clear()
        await self.stop()
        if self._inventing and not self._inventing.done():
            self._inventing.cancel()
            await asyncio.wait({self._inventing})

    async def unload(self, values) -> list[str]:
        await self.quiet()
        return list(dict.fromkeys([*await self.host.unload(values), *(await self.second.unload(values) if self.second.running else [])]))

    async def close(self) -> None:
        await self.quiet()
        if self._warming:
            self._warming.cancel()
        await self.host.shut_down()
        await self.second.shut_down()


class ReadBody(BaseModel):
    turn_id: int


class VoiceBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field("", pattern="^(woman|man|)$")
    about: str = Field(min_length=3, max_length=600)


class OwnVoiceBody(BaseModel):
    about: str = Field("", max_length=600)


def add_voices(app: FastAPI, voices: Voices) -> None:
    def shown() -> dict:
        return {"voices": voices.all(), "making": voices.making and voices.making["name"], "waiting": len(voices._waiting), "problem": voices.problem}

    def somebody(story_id: str, person_id: str) -> Person:
        story = voices.store.get_story(story_id)
        world = world_of(story)
        if person_id == "player":
            age = re.search(r"\d+", world.player.age)
            return Person(name=story["player"]["name"], sex=world.player.pronouns, age=int(age[0]) if age else None, personality=world.player.personality)
        if person_id not in world.characters:
            raise NotFound("That character no longer exists.")
        return world.characters[person_id]

    @app.get("/api/voices")
    async def list_voices():
        return shown()

    @app.post("/api/voices")
    async def make_voice(body: VoiceBody):
        voices.ask_for(body.name, body.kind, body.about)
        return shown()

    @app.post("/api/voices/ready")
    async def make_ready():
        """The narrators to begin with, except those that are there."""
        have = {v["name"] for v in voices.all()} | {w["name"] for w in voices._waiting}
        for name, kind, about in READY:
            if name not in have:
                voices.ask_for(name, kind, about)
        return shown()

    @app.put("/api/voices/file")
    async def own_file(name: str, kind: str, request: Request):
        """The body is the sound itself."""
        data = await request.body()
        if len(data) > 30_000_000:
            raise Invalid("That file is too large. About ten seconds of one person speaking are enough.")
        voices.add(name.strip()[:80] or "My voice", kind if kind in ("woman", "man") else "", "", data)
        return shown()

    @app.get("/api/voices/{voice_id}/sound")
    async def hear(voice_id: str):
        file = voices.file(voice_id)
        if not file.is_file():
            raise NotFound("That voice no longer exists.")
        return FileResponse(file, media_type=sound(file.read_bytes()[:16]))

    @app.delete("/api/voices/{voice_id}")
    async def delete_voice(voice_id: str):
        voices.remove(voice_id)
        return shown()

    @app.get("/api/stories/{story_id}/voices/{person_id}")
    async def voice_words(story_id: str, person_id: str):
        """How the voice of somebody would be described."""
        person = somebody(story_id, person_id)
        mine = next((v for v in voices.all() if v.get("person") == f"{story_id}:{person_id}"), None)
        return {"about": (mine or {}).get("about") or described(person), "voice": mine}

    @app.post("/api/stories/{story_id}/voices/{person_id}")
    async def new_voice(story_id: str, person_id: str, body: OwnVoiceBody):
        person = somebody(story_id, person_id)
        voices.ask_for(person.name, kind_of(person.sex), body.about.strip() or described(person), f"{story_id}:{person_id}")
        return shown()

    @app.post("/api/stories/{story_id}/read")
    async def read(story_id: str, body: ReadBody):
        return await voices.read(story_id, body.turn_id)

    @app.get("/api/reading/{reading_id}/{number}")
    async def piece(reading_id: str, number: int):
        data = (await voices.piece(reading_id, number)).read_bytes()
        return Response(data, media_type=sound(data))

    @app.post("/api/reading/stop")
    async def stop():
        await voices.stop()
        return {"ok": True}
