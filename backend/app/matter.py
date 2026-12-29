"""What is going on, in plain words: the facts everybody who writes or plans a story goes by.

A quest card is a teaser ("eleven names and nine graves"), and a story that begins with one sentence has not even that. A narrator who knows
no more makes up a new explanation whenever the player asks. So the helper works the facts out before the first reply, reads them like a stranger
and puts right what doesn't add up. An open quest has them on itself; without a quest they belong to the situation the story is in.

`matter` is what the people concerned know and say openly, `truth` what the player still has to find out, and who keeps it back."""
import re
import zlib

from pydantic import BaseModel, ConfigDict, Field

from .memory import GROUPS, words
from .roles import StructuredError
from .rules import ask_for_everything
from .speech import QUOTE
from .world import Quest, Situation, World, new_id, plain

OPEN = ("available", "active")
THREADS = 3  # open matters at the same time; a fourth waits
FADES = 12  # replies until something that came up by the way no longer counts as open
AT_ONCE = 3  # explained to the narrator in one go
LONGEST = 2600  # characters of either text
ROUNDS = 2  # how often a text is read and put right

RULES = """
- Keep everything the story, the cards and the texts already settled say. Where they leave a reason, a number, a place or a name open, decide it now in the simplest ordinary way, so that everything fits together.
- If the story has told something in several ways, take the one that fits the cards and the rest best.
- Short, literal sentences. Somebody who has never heard of this must understand each of them at first reading: who, what, where, why. No wit, no hints, no figures of speech, no word such as "the list" before it is said what it is.
- Every number says what it counts, and the numbers add up. If one number is smaller than another, say why.
- If something is only pretended, such as a death, a grave or a name, say so in the same sentence.
- What only some of them know, such as what a letter, a message on a phone or a whisper said, is told together with who knows it: "Only Ada and Ben know that ...". Being in the same room is not knowing it. Somebody who opens a letter or a message reads it silently, unless the story says that they read it aloud.
- Decide. Never write "or", "perhaps" or "some say", and never that something is unknown, unless the people concerned don't know it; then say that.
- Everybody has an ordinary reason for what they do. If they could get what they want more simply without the player's character, say what stands against it.
- Never decide what the player's character does, says, thinks or feels, and give them no past the story doesn't give them.
- Write in English."""

QUEST_WRITER = """You settle the facts of one quest in an interactive story, in plain words. Everybody who tells the story goes by them.
""" + RULES

SITUATION_WRITER = """You settle the facts behind the situation an interactive story is in, in plain words. Everybody who tells the story goes by them. They say why this is happening, and why to the player's character.

- If it isn't plain why the player's character is here, or they come from somewhere else entirely, give a simple reason that has to do with this place and this moment.
- Take the story as it is. A dangerous start has people with a reason to be dangerous. A quiet, everyday one needs no secret, no enemy and no quest: then say who is here, what each of them is busy with and why, and what small thing somebody hopes for.""" + RULES

POSITIVE = """
- Say how things are, never only how they aren't. Instead of "nobody was executed": "All eleven are alive. The reports of their execution are false." Instead of "two graves are missing": "Nine graves are dug. Two more empty graves have to be dug, so that there are eleven." Every number stands beside the thing it counts, in the same sentence."""

MIXER = """You read the settled facts of a story that somebody else will tell. Pick the two or three they would most easily get wrong while telling: a pretence taken for the truth, two numbers or two groups taken for each other, who did something and who only ordered or reported it, who knows something and who doesn't.

- facts: for each, one short sentence of at most 25 words that says how it is, with names and with every number beside what it counts. Only what the text says, nothing new.
- Say how it is, never how it isn't: "All eleven people are alive; the reports of their execution are false."
- If nothing in the text is easily mixed up, leave the list empty. Write in English."""

READER = """You are handed the text below. You have never heard of any of it, and you know nothing else. Go through it statement by statement and ask of each: why? Does it fit the others? Could the people get what they want more simply by themselves?

- first_step: what somebody could do first, where and with whom, in one sentence, only from the text.
- simpler: a simpler way the people have to get what they want, which the text doesn't rule out. Empty if there is none.
- faults: at most six places that don't hold: a step without a reason, a reason that doesn't explain its step, two statements that can't both be true, numbers that don't add up, a person, place or thing that is mentioned but not explained, two possibilities instead of one, a figure of speech. Copy the words and say what is wrong with them.
- Don't ask for more detail, colour or feelings. If the text holds, leave faults empty."""


class Facts(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    happened: str = Field("", description="What has happened before and who did it, in at most four sentences")
    now: str = Field("", description="How things stand now: who and what is where, with every number, in at most four sentences")
    wants: str = Field("", description="Who wants what, and why, one sentence for each person or group")


class QuestFacts(Facts):
    wanted: list[str] = Field([], description="What the player's character is asked to do, one sentence for each step, the first step first. Each says what, where and with whom. Two to five")
    why: str = Field("", description="Why each of these steps is needed, in at most three sentences")
    not_alone: str = Field("", description="Why the one who asks can't do it without help, in one sentence. Empty when nobody asks")
    otherwise: str = Field("", description="What happens, and when, if nobody does it, in one or two sentences")
    to_find_out: str = Field("", description="What the player still has to find out, and who knows it or keeps it back and why, in one to three sentences. Empty if there is nothing")


class SituationFacts(Facts):
    why_you: str = Field("", description="How the player's character got into this, and why it concerns them of all people, in one or two sentences")
    can_do: str = Field("", description="Two things that could be done first, where and with whom, as possibilities, in one or two sentences")
    otherwise: str = Field("", description="What happens, and when, if nobody does anything, in one or two sentences")
    to_find_out: str = Field("", description="What the player's character doesn't know yet, and who knows it or keeps it back and why, in one to three sentences. Empty if there is nothing")


class Stumble(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    words: str = Field("", description="The words of the text, copied")
    wrong: str = Field("", description="What doesn't follow, contradicts or is missing, at most 25 words")


class Mixed(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    facts: list[str] = Field([], description="Two or three sentences, or none")


class ReadAsStranger(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    first_step: str = ""
    simpler: str = Field("", description="At most 25 words, or empty")
    faults: list[Stumble] = []


async def work_out(roles, story_id: str, prompt: str, shape: type[Facts], about: str, task: str, at: dict, slips=lambda text: []) -> None:
    """Writes the facts, has them read by somebody who knows nothing, and puts them right. `at` keeps what was reached when the player goes on meanwhile.
    `slips` finds the sentences that give a secret to somebody who can't know it."""
    at["tries"] += 1
    if at["tries"] > 8:  # interrupted again and again
        at["over"] = True
    try:
        if not at["over"] and not at["text"][0]:
            at["text"] = written(await roles.ask(story_id, prompt, f"{about}\n\n{task}", shape, 1100))
            at["over"] = not at["text"][0]
        while not at["over"] and at["round"] < ROUNDS:
            text = as_read(*at["text"])
            if at["faults"] is None:
                found = await roles.ask(story_id, READER, f"The text:\n{text}", ReadAsStranger, 600)
                simpler = [Stumble(words=found.simpler, wrong="This would be simpler. Say what stands against it, or change what they want.")] if found.simpler.strip() else []
                at["faults"] = [*slips(" ".join(at["text"])), *undecided(at["text"][0]), *simpler, *(f for f in found.faults if f.wrong.strip())][:8]
            if not at["faults"]:
                break
            listed = "\n".join(f"- “{f.words}”: {f.wrong}" for f in at["faults"])
            better = written(await roles.ask(
                story_id, prompt, f"{about}\n\nYour text:\n{text}\n\nSomebody who had never heard of it read this and stumbled here:\n{listed}\n\n{task} Write the text again: settle each of these, and keep everything else as it is.", shape, 1100))
            at["text"] = better if better[0] else at["text"]
            at["faults"], at["round"] = None, at["round"] + 1
        at["text"] = without(at["text"], slips)
        at["over"] = True
    except StructuredError:
        at["over"] = True  # a text nobody has checked is better than a new reason in every reply


def without(text: tuple[str, str], slips) -> tuple[str, str]:
    """What still gives a secret away after being put right is left out. Better a gap than somebody who knows everything."""
    def clean(part: str) -> str:
        bad = {f.words for f in slips(part)}
        return " ".join(s for s in sentences(part) if s not in bad) if bad else part
    matter, truth = map(clean, text)
    return (matter, truth) if matter else text


def fresh() -> dict:
    return {"id": new_id(), "text": ("", ""), "faults": None, "round": 0, "tries": 0, "over": False}


# --- while the story goes on ---

KEEPER = """You keep the facts behind an interactive story. Read the facts, the player's newest words and the reply, and say three things.

- asked_why: when the player asks for a reason or an explanation that the facts don't give, although it belongs to them: the answer, as one or two short, literal sentences. If the reply gives one that fits all the facts, take that one. If the people concerned don't know it, say so. Decide, without "or" and "perhaps". Empty when the facts answer it already, when nothing was asked, or when it has nothing to do with them.
- belongs_to: the number of the facts the answer belongs to.
- secret: true when the reply kept the answer back.
- left_behind: true only when the player has clearly turned to something else and the reply is about people and matters that none of the facts are about. A walk, a rest, small talk or a step towards one of them is not enough.
- brought_up: something new in the reply that needs an explanation the facts don't give: somebody wants something of the player's character, hides something from them, or something strange happened that they are meant to wonder about. Say what it is in one sentence, only what the reply told. A mere detail, a mood, weather, a passer-by or anything the facts explain is nothing of the kind. Usually empty.
- brought_up_quote: the words of the reply that show it, copied exactly, at most fifteen."""


class Kept(BaseModel):
    model_config = ConfigDict(json_schema_extra=ask_for_everything)

    asked_why: str = Field("", description="At most 50 words, or empty")
    belongs_to: int = 1
    secret: bool = False
    left_behind: bool = False
    brought_up: str = Field("", description="At most 25 words, or empty")
    brought_up_quote: str = Field("", description="Copied exactly, or empty")


# --- the texts ---

SENTENCE = re.compile(r"(?<=[.!?])[\"”»'’]?\s+(?=[\"“„«]?[A-Z0-9])|\n+")
UNDECIDED = re.compile(r"\b(?:or|either|perhaps|maybe|possibly)\b", re.I)
KEEPS_BACK = re.compile(r"\bkeeps back\b", re.I)


def sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE.split(text) if s and s.strip()]


def divided(matter: str, truth: str = "") -> tuple[str, str]:
    """World files of the first days have one text, which ends with what somebody "keeps back"."""
    rows = sentences(matter)
    cut = next((i for i, s in enumerate(rows) if i >= len(rows) - 3 and KEEPS_BACK.search(s)), None)
    return (matter.strip(), truth.strip()) if truth.strip() or cut is None else (" ".join(rows[:cut]), " ".join(rows[cut:]))


def written(found: Facts) -> tuple[str, str]:
    """(matter, truth) from the answer; empty when it says too little to go by."""
    flat = lambda t: " ".join(t.split())  # noqa: E731
    whole = lambda t: t if not t or t[-1] in ".!?\"”" else f"{t}."  # noqa: E731
    cut = lambda t: t if len(t) <= LONGEST else t[:LONGEST].rsplit(". ", 1)[0] + "."  # noqa: E731
    rows = [found.happened, found.now, found.wants]
    if isinstance(found, QuestFacts):
        if not any(map(str.strip, found.wanted)):
            return "", ""
        rows += [*found.wanted[:6], found.why, found.not_alone, found.otherwise]
    else:
        rows += [found.why_you, found.can_do, found.otherwise]
    if not (found.happened.strip() or found.now.strip()):
        return "", ""
    truth = whole(flat(found.to_find_out))
    return cut(" ".join(whole(t) for t in map(flat, rows) if t)), "" if plain(truth) in ("none", "nothing", "empty", "") else cut(truth)


def as_read(matter: str, truth: str) -> str:
    return matter + (f"\nNot known to everybody: {truth}" if truth else "")


def undecided(text: str) -> list[Stumble]:
    return [Stumble(words=s, wrong="It leaves open which of them is true. Decide for one.") for s in sentences(text) if UNDECIDED.search(QUOTE.sub("", s))]


def steps(objective: str) -> list[str]:
    return [s.strip() for s in objective.split(";") if s.strip()]


def still_to_do(quest) -> str:
    """The objective as the models read it, with what is done marked."""
    done = {plain(d) for d in quest.done}
    return "; ".join(f"{s} [done]" if plain(s) in done else s for s in steps(quest.objective))


def tick_off(quest, reported: list[str], passage: str) -> list[str]:
    """Steps the record keeper says are done. They have to be steps of this quest, and the passage has to speak of them."""
    fresh = []
    known, told = {plain(d) for d in quest.done}, alike(words(passage))
    for step in steps(quest.objective):
        about = words(step)
        if plain(step) in known or not any(plain(r) == plain(step) or about and len(about & words(r)) > len(about) / 2 for r in reported):
            continue
        if len(about & told) >= min(2, len(about)):
            fresh.append(step)
    quest.done += fresh
    return fresh


# --- who is told what ---

def in_use(world: World) -> bool:
    return world.house("world.matter", "on") != "off"


def current(world: World) -> Situation | None:
    """What the story as a whole is in."""
    return next((s for s in reversed(world.situations) if not s.kind), None)


def threads(world: World, count: int) -> int:
    """How many matters are open now."""
    return sum(q.status in OPEN for q in world.quests.values()) + sum(bool(s.kind) and count - s.at < FADES for s in world.situations)


def add_thread(world: World, new: Situation) -> None:
    """Beside the situation, never in its place."""
    beside = [s for s in world.situations if s.kind][-3:]
    world.situations = [*(s for s in world.situations if not s.kind), *beside, new]


def writer(prompt: str, values) -> str:
    return prompt + (POSITIVE if values["world.matter_positive"] else "")


def mark(m) -> str:
    """Of the text of one matter. A changed text gets new reminders."""
    return f"{zlib.crc32(m.matter.strip().encode()):08x}"


def unreminded(world: World) -> list:
    return [m for m in settled(world)[:4] if mark(m) not in world.reminders]


NEGATIVE = re.compile(r"\b(?:no|not|never|none|nobody|nothing|neither|nor|without|cannot)\b|n['’]t\b", re.I)  # the word that gets lost


def easily_mixed(found: Mixed, text: str) -> list[str]:
    """Only what the text itself says, with no number of its own."""
    said, numbers, out = alike(words(text)), {n for n, *_ in counted(text)}, []
    for fact in found.facts:
        fact = " ".join(fact.split())
        about = words(fact)
        if 2 <= len(about) and len(fact) <= 220 and len(about & said) >= len(about) * 0.6 and {n for n, *_ in counted(fact)} <= numbers and not UNDECIDED.search(fact) and not NEGATIVE.search(fact):
            out.append(fact.rstrip(".") + ".")
    return list(dict.fromkeys(out))[:3]


def reminder(world: World, said: str = "") -> str:
    """Right beside the player's words, because the facts themselves stand far away by then."""
    rows = [f for m in explained(world, said) for f in world.reminders.get(mark(m), [])][:4]
    return "\nEasily mixed up, and this is how it is: " + " ".join(rows) if rows else ""


def room(state: dict) -> int:
    """Tokens for facts that are added after the prompt was built: those of a request or an event that waits."""
    waiting = [x for x in (state.get("coming"), state.get("random_event")) if x]
    return max((len((x.get("matter") or "") + (x.get("truth") or "")) // 3 for x in waiting), default=0)


def behind(m) -> str:
    """For a request or an event that is told with the next reply."""
    return (f" What is behind it is settled; add no other cause, number, name or step: {m.matter}" + (f" SECRET, never stated outright: {m.truth}" if m.truth else "")) if m.matter else ""


def hand_over(world: World) -> None:
    """Somebody has asked for what was worked out before: the quest made from it takes the facts along."""
    if not (due := world.coming):
        return
    for q in world.quests.values():
        if q.giver and q.giver == due.giver and q.status in OPEN:
            if not q.matter.strip() and due.matter:
                q.matter, q.truth = due.matter, due.truth
            world.coming = None


def settled(world: World) -> list:
    """Everything whose facts are worked out: the newest situation first, then the open quests, then what the story has left behind."""
    if not in_use(world):
        return []
    now = s if (s := current(world)) and s.matter.strip() else None
    before = [s for s in reversed(world.situations) if s is not now and s.matter.strip()]
    return [*([now] if now else []), *(q for q in world.quests.values() if q.status in OPEN and q.matter.strip()), *before]


def unexplained(world: World) -> list[str]:
    """What needs its facts worked out: open quests without any, or else the situation, if there is none or the player has left it behind."""
    if not in_use(world):
        return []
    quests = [k for k, q in world.quests.items() if q.status in OPEN and not q.matter.strip()]
    nothing = not current(world) and not any(q.status in OPEN for q in world.quests.values())
    new = world.brought_up and threads(world, world._replies) < THREADS
    return [*quests[:2], *(["situation"] if nothing or world.left_behind else []), *(["brought_up"] if new else [])]


def explained(world: World, said: str = "", told: str = "") -> list:
    """What counts right now: the situation, the quests whose giver is here, and what is being talked about."""
    here = {p.name for p in world.characters.values() if p.here}
    talk = words(f"{said} {told}") - words(world.house("name", ""))
    rows = settled(world)
    now = current(world)
    near = [m for m in rows if m is now or m.giver and m.giver in here or isinstance(m, Quest) and len(words(m.name) & talk) >= min(2, len(words(m.name)) or 1) or len(words(m.matter) & talk) >= 4]
    return near[:AT_ONCE] or [m for m in rows if isinstance(m, Quest) and m.status == "active"][-1:]


def gives_away(world: World, text: str, passage: str) -> bool:
    """The record keeper reads the secrets too. Does this say one that the passage doesn't tell?"""
    said, shown = words(text) - words(world.house("name", "")), alike(words(passage))  # a passage says "you", so the player's name gives nothing away
    for m in [*settled(world), *([world.coming] if world.coming else [])]:
        for s in sentences(m.truth):
            shared = said & words(s)
            if s not in m.told and len(shared) >= 2 and shared - shown:
                return True
    return False


def for_narrator(rows: list) -> str:
    """In place of the teaser."""
    lines = [f"- {m.name or 'The situation'}: {m.matter}" + (f"\n  SECRET, and just as true. The player hasn't found it out yet; never state it outright, and let nothing contradict it: {m.truth}" if m.truth else "") for m in rows]
    return ("What is really going on. This is how it was when it was settled, and only what the story has told since has changed it. Whoever explains it says this, in their own voice, and adds no other cause, number, name or step. "
            "Only somebody who can know it explains it: what is said to be known to a few, or reached the player's character in private, stays unsaid and unhinted by everyone else until they are told. "
            "What it doesn't say, they don't know, and they say so plainly:\n" + "\n".join(lines)) if lines else ""


def for_planner(world: World) -> str:
    """Fixed for whoever plans."""
    lines = [f"- {m.name or 'The situation'}: {as_read(m.matter, m.truth)}" for m in settled(world)[:4]]
    return ("What is really going on. This is settled: build on it, and add no other cause, plot, number or reason:\n" + "\n".join(lines)) if lines else ""


def alike(stems) -> set[str]:
    """With the words that mean the same."""
    return {w for s in stems for w in (s, *GROUPS.get(s, ()))}


def hear(world: World, passage: str) -> None:
    """Notes which sentences the player has been told by now. Only those are shown to them."""
    heard, counts = alike(words(passage)), {n for n, _, _ in counted(passage)}
    for m in settled(world):
        names = words(" ".join([m.giver, *m.people]))
        for text, share in ((m.matter, 0.5), (m.truth, 0.65)):
            for s in sentences(text):
                about = words(s) - names
                if re.search(r"\bcould\b|\bcan\b(?! not)", s) and not isinstance(m, Quest):
                    continue  # a possibility is for the narrator, and no news
                if s not in m.told and len(about) > 1 and len(about & heard) >= max(2, len(about) * share) and {n for n, _, _ in counted(s)} <= counts:
                    m.told.append(s)


def known(m) -> list[str]:
    """What the player has been told of it, in the order of the text."""
    return [s for s in sentences(f"{m.matter}\n{m.truth}") if s in m.told]


def note_new(world: World, found: Kept, passage: str) -> bool:
    """The narrator has come up with something by itself. It is explained before it is told any further."""
    text, quote = " ".join(found.brought_up.split())[:240], plain(found.brought_up_quote)
    if not text or len(quote.split()) < 3 or f" {quote} " not in f" {plain(passage)} " or len(words(text) & words(passage)) < 2:
        return False
    if any(len(words(text) & words(m)) > len(words(text)) * 0.6 for m in [*world.brought_up, *(f"{s.name} {s.matter} {s.truth}" for s in settled(world))]):
        return False
    world.brought_up = [*world.brought_up, text][-2:]
    return True


def add_reason(world: World, found: Kept, rows: list) -> bool:
    """What the player asked and the facts didn't say stays the same from now on."""
    text = " ".join(found.asked_why.split())
    if not text or not 0 < found.belongs_to <= len(rows) or UNDECIDED.search(QUOTE.sub("", text)) or len(text) > 400:
        return False
    m = rows[found.belongs_to - 1]
    has = words(f"{m.matter} {m.truth}")
    if not words(text) - has or not words(text) & has or miscounted(world, text) or len(m.matter) + len(m.truth) > 2 * LONGEST:
        return False
    text = text if text[-1] in ".!?" else f"{text}."
    if found.secret:
        m.truth = f"{m.truth} {text}".strip()
    else:
        m.matter = f"{m.matter} {text}"
    return True


# --- numbers ---

UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_NUMBER = rf"(?:\d{{1,3}}(?![\d.,:]*\d)|(?:{'|'.join(TENS)})(?:[- ](?:{'|'.join(list(UNITS)[1:10])}))?|{'|'.join(list(UNITS)[1:])})"
COUNT = re.compile(rf"\b(?P<all>all|the|these|those|my|your|his|her|our|their)?(?:^|\s+|(?<=\W)|\b)(?P<n>{_NUMBER})\b(?P<rest>(?:[ -][a-z]+){{0,3}})", re.I)
# "eleven people", "eleven men", "eleven of them": the same thing by another name.
SAME = {w: "people" for w in ("people", "person", "man", "woman", "soul", "prisoner", "victim", "name", "execution", "refugee")}
NO_THING = {"of", "and", "or", "in", "on", "at", "to", "is", "are", "was", "were", "have", "had", "has", "will", "would", "that", "who", "which", "by", "from", "for", "as", "times", "o"}


def number(text: str) -> int:
    text = text.casefold()
    if text.isdigit():
        return int(text)
    first, _, last = text.replace("-", " ").partition(" ")
    return TENS.get(first, 0) + UNITS.get(last or "zero", 0) if first in TENS else UNITS[first]


def _thing(word: str) -> str:
    one = {"people": "person", "men": "man", "women": "woman"}.get(word, word)
    one = one[:-3] + "y" if one.endswith("ies") else one[:-1] if one.endswith("s") and not one.endswith("ss") else one
    return SAME.get(one, one)


def counted(text: str) -> list[tuple[int, list[str], str]]:
    """(number, the words after it as things, the word before it) for every count of two and more."""
    out = []
    for m in COUNT.finditer(text):
        if (n := number(m["n"])) < 2:
            continue
        things = []
        for w in m["rest"].casefold().replace("-", " ").split():
            if w in NO_THING:
                break
            if w != "more":
                things.append(_thing(w))
        out.append((n, things, (m["all"] or "").casefold()))
    return out


def miscounted(world: World, passage: str, before: str = "") -> list[str]:
    """Counts of the newest reply that the settled facts rule out. Small and exact: only what can't be a part of the whole, and only
    in a sentence that is about the matter. `before`: what was told and typed earlier, because a number from there may be about something else."""
    out: list[str] = []
    everywhere = [n for n, _, _ in counted(before)]
    for q in settled(world):
        right: dict[str, set[int]] = {}
        for n, things, _ in counted(f"{q.matter} {q.truth}"):
            for t in things:
                right.setdefault(t, set()).add(n)
        about, rows = words(q.matter), sentences(passage)
        for i, s in enumerate(rows):
            for n, things, lead in counted(s):
                near = words(" ".join(rows[max(0, i - 1): i + 2])) & about
                known = next((t for t in things if t in right), "")
                if known:
                    whole = right[known]
                    # Fewer may be a part of them, and fewer days are left tomorrow.
                    wrong = n not in whole and (n > max(whole) or lead == "all") and len(near - words(known)) >= 2
                    if wrong:
                        out.append(_put_right(q, s, [known], right))
                elif lead == "all" and not things and right.get("people") and n > max(right["people"]) and everywhere.count(n) == 0 and [x for x, _, _ in counted(passage)].count(n) == 1 and len(near) >= 3:
                    out.append(_put_right(q, s, ["people"], right))
    return list(dict.fromkeys(out))[:2]


def _put_right(quest, wrong: str, things: list[str], right: dict[str, set[int]]) -> str:
    """With the sentences of the matter that count this very thing."""
    says = [s for s in sentences(quest.matter) if any(set(things) & {*t} for _, t, _ in counted(s))][:2]
    return f"The number in “{wrong[:160]}” is wrong. {' '.join(says) or 'It is ' + ', '.join(str(n) for t in things for n in sorted(right[t])) + '.'}"[:420]
