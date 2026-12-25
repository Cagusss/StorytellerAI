"""The prompt for a MiniMax H3 video that acts out what happens in the story.

The model only picks what happens and in which order. The app finds the spoken lines, sets the times of the cuts and builds the form
H3 was trained on, so none of that can come out wrong.
"""
import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .cards import NAME_FILLER
from .images import UNSAFE, by_label, looks_of, short_setting, words_for_world
from .rules import ask_for_everything

WRITER = """You turn a passage of a story into a short video of {seconds} seconds. The video generator doesn't know the story and shows only what you write, so someone who hasn't read it must be able to see what happens.

First decide the `event`: the one thing in the passage that changes something between people or in the place, such as a theft found out, an attack, a door giving way, a confession. Then act it out from its beginning, through what it sets off, to its visible result.

- `event`: that change in one sentence: who does what to whom, and what is different at the end.
- `opening`: where it is and where everyone stands at the first moment. One sentence.
- `beats`: exactly {beats} steps, in the order they happen, filling all {seconds} seconds. Each step is one or two sentences: who does what, with which part of the body, to whom or what, and what that moves or causes. Each step follows from the one before, and people react to each other.
- Use whole movements that change the picture: walks up to, turns round, grabs, pulls away, throws open, kneels, hands over, points, backs off, falls. A tightened jaw, a glance or a trembling hand is only the end of a larger movement, never a step of its own.
- The last step shows the result, clearly different from the opening.
- If people in the passage mostly talk, think or wait, show what they talk about through what they do: they step closer, hold up the thing in question, turn on each other, block the way.
- Stay true to the passage: what happens there happens here, with the same people doing the same things. You may add how a movement looks. Never add a new person, a wound, a death, a decision or an outcome that isn't there.
- `camera`: how the camera follows the event, as one full sentence{camera}.
- `setting`: the kind of world in two to eight words that a video generator knows, such as "1920s big city, early electricity" or "steam-powered fantasy empire". No names. Its time and technology show in clothes, things, buildings and light; never put in what this world doesn't have.
- `sound`: what is heard, in the order it happens, one to three sentences: the sounds of these actions and of the place. No music and no voices.
- Call each person you are given exactly by the words in quotes, such as "the female drow", every time. Never use a name or "you", and never describe their body, face, hair or usual clothes.
- English, present tense, visible things only: no thoughts, no comparisons, no story explanations. Say what is there, never what isn't.
- Every person is a fully clothed adult. No nudity, no sexual content and no gore, even if the passage has them; show another moment of the scene, or the place itself, instead."""

FROM_PICTURE = """- The video starts exactly on a picture you are told about, and everyone is where the picture shows them. `opening` names them there in a few words, without describing the picture again. The first step already sets them moving. The picture is one instant of the passage: act out the passage from that instant on, and don't repeat what has already happened in it."""

LINES = """- `line` of a step: the number of the line from the list that is spoken in that step, or 0. `speaker`: who says it, in the words in quotes. Use {some}, at most {words} words in all. Only who really says a line in the passage may speak it. The speaker does something while speaking."""
SOME = {"quote": "the one line that carries the event", "lines": "the lines that carry the event, in their order"}

CUTS = """- `cut` of a step: true if the video cuts to a new view at the start of that step. Cut only to show something new: another person's reaction, another place, what someone has found. At most {cuts}, never in the first step. After a cut, say first what is seen now."""

MUSIC = "- `music`: one or two sentences on the music under the video: instruments, tempo and mood, and how it changes with the event. No titles, no artists, no singing."

PERSON = "Nothing from the story is given for this moment, so show this person doing one thing that is typical of them and their work, from start to finish, with something in their hands or around them."
PLACE = "The place is empty: no people and no animals. Something happens to it all the same, and it looks different at the end: the weather turns, a gust throws a shutter open, a fire flares up, a rock face gives way, light breaks through. Take what fits this place."

ACTION = {"calm": -1, "eventful": 0, "dramatic": 1}  # videos.action: steps more or fewer
CAMERA = {
    "auto": "", "follow": "; it moves along with whoever acts", "still": "; it stays where it is, wide enough for everything that happens",
    "handheld": "; it is held by hand, close to the people",
}


def beats_for(seconds: float, action: str = "eventful") -> int:
    """About one step for every two seconds; with less time each, H3 squeezes them together."""
    return max(2, min(8, round(seconds / 2.2) + ACTION[action]))


def words_for(seconds: float) -> int:
    """Spoken words that fit and leave time to act: about two and a half are said in a second, for two thirds of the video."""
    return round(seconds * 1.7)


def cuts_for(seconds: float, wish: str, from_picture: bool) -> int:
    """H3 knows a new view only from the first picture, so by itself a video that starts on one has no cuts."""
    if wish == "none" or (wish == "auto" and from_picture):
        return 0
    if wish == "several":
        return 1 if seconds <= 7 else 2 if seconds <= 11 else 3
    return 2 if seconds >= 12 else 1 if seconds >= 8 else 0


def presentable(value: str) -> str:
    value = " ".join(re.sub(r"</?d>|<Picture \d+>|\[Shot \d+\]", "", value).split())
    if UNSAFE.search(value):
        raise ValueError("it must not mention nudity or sexual content; everyone is fully clothed")
    return value


class Beat(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    what: str = Field(description="What happens in this step")
    line: int = Field(0, description="Number of the line spoken here, or 0")
    speaker: str = Field("", description="Who says it, in the words in quotes")
    cut: bool = Field(False, description="A cut to a new view at the start of this step")

    _clean = field_validator("what", "speaker")(presentable)


class VideoPrompt(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    event: str = Field("", description="What changes, in one sentence")
    setting: str = ""
    opening: str
    beats: list[Beat] = Field(min_length=1)
    camera: str = ""
    sound: str = ""
    music: str = ""

    _clean = field_validator("opening", "camera", "sound", "music")(presentable)

    @field_validator("setting")
    @classmethod
    def short(cls, value: str) -> str:
        return short_setting(value)

    @field_validator("beats")
    @classmethod
    def told(cls, value: list[Beat]) -> list[Beat]:
        if not (value := [b for b in value if b.what]):
            raise ValueError("it has no steps")
        return value


def shape(beats: int, speech: bool, cuts: bool, music: bool) -> type[VideoPrompt]:
    """What the model is asked for this time: so many steps, and nothing it has no use for. Any usable answer is still taken."""
    class Asked(VideoPrompt):
        @classmethod
        def model_json_schema(cls, *args, **more) -> dict:
            schema = super().model_json_schema(*args, **more)
            schema["properties"]["beats"] |= {"minItems": beats, "maxItems": beats}
            step = schema["$defs"]["Beat"]
            for where, field, wanted in ((step, "line", speech), (step, "speaker", speech), (step, "cut", cuts), (schema, "music", music)):
                if not wanted:
                    del where["properties"][field]
                    where["required"].remove(field)
            return schema
    Asked.__name__ = "VideoPrompt"
    return Asked


# --- what is said in the passage ---

QUOTED = re.compile(r"[\"“]([^\"“”]+)[\"”]")


def spoken(turns: list[dict], limit: int) -> list[dict]:
    """The lines of a passage that are short enough for the video, whole sentences and word for word. `by` is known only for the player."""
    found: list[dict] = []
    for turn in turns:
        said = [turn["text"]] if turn["kind"] == "say" else QUOTED.findall(turn["text"])
        for text in said:
            text = " ".join(re.sub(r"[<>\"“”]", "", text).split())
            # What is said ends in a mark; the name of an inn in quotes doesn't.
            if turn["kind"] != "say" and not re.search(r"[.,!?…—–-]$", text):
                continue
            for part in re.split(r"(?<=[.!?…])\s+", text):
                count = len(part.split())
                if not re.search(r"\w", part) or count > limit or UNSAFE.search(part):
                    continue
                part = part if part[-1] in ".!?…" else part.rstrip(",;:—– -") + "."
                if part not in [f["text"] for f in found]:
                    found.append({"text": part, "words": count, "by": "player" if turn["kind"] == "say" else None})
    return found[-12:]


def listed(lines: list[dict], player: str) -> str:
    return "\n".join(["Lines that are said:", *(f'{n}. "{x["text"]}"' + (f' (said by "{player}")' if x["by"] and player else "") for n, x in enumerate(lines, 1))]) if lines else ""


# --- the form ---

STILL = re.compile(r"\b(frozen|freez\w+|motionless|tableau|unmoving|(?:stands?|remains?|stays?|holds?) (?:\w+ )?(?:still|rigid|motionless))\b", re.IGNORECASE)
SMALL = re.compile(r"\b(knuckles|jaw (?:tightens|clenches|sets)|twitch\w*|grip tightens|tightens (?:his|her|their) grip|eyes (?:shift|flick|narrow|dart)\w*|breath (?:catches|hitches))\b", re.IGNORECASE)


def dull(answer: VideoPrompt) -> list[int]:
    """The steps in which people only stand there or twitch."""
    return [n for n, b in enumerate(answer.beats, 1) if STILL.search(b.what) or (SMALL.search(b.what) and len(b.what.split()) < 16)]


def too_still(answer: VideoPrompt) -> str:
    """What to tell the model for its one second try, or nothing."""
    steps = dull(answer)
    if len(steps) * 3 <= len(answer.beats):
        return ""
    return (f"Your first try was too still. In {'step' if len(steps) == 1 else 'steps'} {', '.join(map(str, steps))} people only stand there or barely move:\n"
            + "\n".join(f"{n}. {b.what}" for n, b in enumerate(answer.beats, 1)) + "\nWrite all of it again, with whole movements that change the picture and move the event on.")


def sentence(text: str) -> str:
    text = text.strip()
    return "" if not text else text[:1].upper() + text[1:] + ("" if text[-1] in ".!?" else ".")


def who(speaker: str, people: list[dict]) -> dict | None:
    """By label, and by name too: a model often answers with the name. The longest match counts."""
    said = speaker.casefold()
    names = [(w.casefold(), p) for p in people for w in (p["label"], p["label"].removeprefix("the "), p["name"], *p["name"].split())]
    names = [(w, p) for w, p in names if len(w) > 2 and w not in NAME_FILLER]
    return next((p for w, p in sorted(names, key=lambda x: -len(x[0])) if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", said)), None)


def stamp(seconds: float) -> str:
    return f"{int(seconds // 60):02}:{seconds % 60:06.3f}"


def assemble(answer: VideoPrompt, people: list[dict], lines: list[dict], *, seconds: float, style: str = "", extra: str = "", looks: bool = True,
             cuts: int = 0, most_lines: int = 99, music: bool = False, atlas=None) -> str:
    """`looks`: add what people look like, where no picture shows it. `cuts`: how many are allowed."""
    said = lambda text: sentence(by_label(text, people))  # noqa: E731
    speakers: dict[str, int] = {}
    used, budget, parts = set(), words_for(seconds), []
    for beat in answer.beats:
        text, words = said(beat.what), 0
        if 0 < beat.line <= len(lines) and beat.line not in used and len(used) < most_lines:
            line = lines[beat.line - 1]
            person = next((p for p in people if p["id"] == line["by"]), None) if line["by"] else who(beat.speaker, people)
            if person and line["words"] <= budget:
                number = speakers.setdefault(person["id"], len(speakers) + 1)
                text += f" {person['label'][:1].upper()}{person['label'][1:]} (S{number}) says: <d>[English] {line['text']}</d>"
                used.add(beat.line)
                words = line["words"]
                budget -= words
        # A step with speech lasts as long as the words take.
        parts.append((text, beat.cut, max(1.0, words / 2.5 + 0.4)))
    opening = said(answer.opening)
    start = [sentence(style), sentence(extra), words_for_world(answer.setting, atlas), opening, said(answer.camera)]
    if people:
        # What someone looks like is in the picture already, or it comes from their card, as in the pictures.
        start += looks_of(" ".join([opening, *(t for t, *_ in parts)]), people, False) if looks else []
        start.append("Everyone is fully clothed.")
    text = "[Shot 1] " + " ".join(s for s in start if s)
    whole, at, shot, last = sum(w for *_, w in parts), 0.0, 1, 0.0
    for n, (what, cut, weight) in enumerate(parts):
        begins = seconds * at / whole
        # A shot under two seconds is only a flicker.
        if cut and n and shot <= cuts and begins - last >= 2 and seconds - begins >= 2:
            shot, last = shot + 1, begins
            text += f" [Shot {shot}] At {stamp(begins)}, the camera cuts to a new view. {what}"
        else:
            text += f" {what}"
        at += weight
    if people and not speakers:
        text += " Everyone's lips stay closed."
    return "\n".join((f"integrated_multimodal_description: {text}", f"overall_soundscape: {said(answer.sound) or 'The quiet sounds of the place.'}",
                      f"non_diegetic_music: {(sentence(answer.music) if music else '') or 'N/A'}"))


def first_moment(prompt: str) -> str:
    """What the video's own prompt says about its beginning, for the picture it is to start on."""
    text = re.sub(r"<d>.*?</d>", "", prompt.partition("\noverall_soundscape:")[0].partition("[Shot 1]")[2] or prompt)
    return " ".join(text.split())[:900]
