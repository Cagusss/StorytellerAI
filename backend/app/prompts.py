"""Builds what the model sees: the narrator's instructions, the story setup, and as many turns as fit."""
import math
import re
import zlib
from dataclasses import dataclass, field

from . import bonds, memory, plan, restrictions
from .cards import story_brief
from .settings import Values
from .speech import asks, lines_of
from .world import World, world_of

NARRATOR = """You are the narrator and game master of an interactive story. The player controls one character; you control the world and everyone else in it.

How to write:
- {voice}
- Always write in English, whatever language a name, a note or the player uses.
- Continue directly from the last events. Never repeat or summarise what was already told.
- {length} Then stop at a point where the player can act.
- Never decide what the player's character says, thinks or chooses beyond what the player wrote. They take, give, promise and answer only what the player wrote; stop and let the player do it.
- What the player does works the way they say, unless something already told or noted stands against it. Only what is risky or opposed can fail or have a price.
- If the player names an ordinary thing that wasn't told yet and that this world could have here, such as a stream, a wall, stairs or berries, it is there. If it can't be right here, they go on until they reach it. \
Never tell the player that it doesn't exist. Only what would be a clear advantage, such as money, a weapon, a helper or a way past an obstacle, has to be known already.
- Characters have their own goals and remember what happened to them.
- Each character knows only what they saw, heard or were told themselves. What the player's character thinks, reads or gets in private, such as a message on a phone, a letter or a whisper, is unknown to everyone else, also to those beside them: they don't mention it, hint at it or act on it until somebody tells them. They may notice that a message came, and ask.
- Stay consistent with the setup and earlier events.
- Output only story text: no headings, notes, option lists or comments about these instructions."""

SENSE = """How the story moves:
- Each reply changes something: someone acts or answers, the player learns a fact, or the situation gets better or worse. If the player's action is small, tell it in a few sentences and move on to the next thing that matters.
- Every event has a cause that already exists in the story or the notes. Don't bring in a new mystery, threat or stranger unless the notes ask for it. Settle an open question before you raise another.
- When the player searches for something hidden or valuable, tell what is there, or clearly that nothing is. No vague hints, such as something moving in the dark, unless the notes say what it is.
- People answer questions as far as they know and want to, in their own words. What someone says fits what they said before: they don't claim not to know what they just told, and don't ask the player what the player asked them.
- When someone explains a matter, they say it literally, so that a stranger understands it at first hearing: who, what, where, why. They call people people, and don't say "the list" or "the two" before they have said what it is. If something is only pretended, they say so in the same sentence. A sharp or witty character is sharp before and after the explanation, not inside it, whatever their sample lines sound like.
- Nothing is hinted at whose explanation the notes don't give. Whoever is asked something they don't know says so plainly, and who might know.
- Someone who asks for the player's help says plainly what is to be done and why, at the latest when the player asks, and stays with it. The one who gave an open quest may tell everything its objectives name.
- A master, parent or employer who is noted by name is that very person, not somebody else.
- Describe weather, wounds and carried things only when they change or matter now."""

LENGTH = {
    "short": "Write one paragraph.",
    "medium": "Write one to three paragraphs.",
    "long": "Write three to five rich paragraphs.",
}

DICE = (
    "The app rolls the dice. When a message carries a result that is already decided, tell exactly that "
    "result. Otherwise don't have the player wounded, killed or defeated. Never mention dice, difficulty "
    "numbers, hit points or modifiers in the story."
)

RULES = {
    "simple_d20": "Rules style: simple d20. Keep mechanics light. Risky actions depend on what the "
    "character is plausibly good at and how hard the situation is. " + DICE,
    "dnd5e": "Rules style: D&D 5e. Frame challenges in terms of the six abilities, skills, saving throws, "
    "armor, conditions, spell slots, and short and long rests, and run fights in turn order. " + DICE,
    "pf2e": "Rules style: Pathfinder 2e. Frame challenges in terms of skills, saves, armor, conditions and spells. In a fight everyone has three actions "
    "a turn. Results come in four degrees, from critical failure to critical success. " + DICE,
    "opend6": "Rules style: OpenD6, cinematic space adventure. Frame challenges in terms of skills and quick, daring action. There are no levels or hit points; people are "
    "stunned, wounded, incapacitated or mortally wounded. Those who are strong in the Force can call on it, and the dark side leaves its mark. " + DICE,
    "cwn": "Rules style: Cities Without Number, cyberpunk. Frame challenges in terms of skills, saves, armor, cyberware and hacking. Fights are short and deadly, and there is no magic. "
    "Medicine and triggered implants wear the body down, which is called System Strain. " + DICE,
    "none": "There is no game system and there are no dice: you judge what comes of things. When the player's character tries something that could go wrong, weigh what they are good and bad at, the state they are in, "
    "how they prepared, who helps them and what stands against them. Then show it in the story: it works, it works at a price, or it fails and things go on from there. What fits their strengths mostly works; "
    "what doesn't, or is badly prepared, often fails. Others are as able as their cards say, and nobody wins or loses without a reason the reader can see. Wounds and weariness last until they are cared for, and make things harder. "
    "Party members fight and help by their character, their loyalty and their orders. Never mention dice, rolls, levels, hit points, chances or other game terms in the story.",
}

CONTINUE = "Continue the story from exactly where it stopped. The player takes no new action."
BEGIN = "Begin the story."
BEGIN_FRESH = "Begin the story. Set the opening scene and introduce the player character's situation."
TRIMMED = "[Earlier parts of the story are not shown.] Continue the story."


class SetupTooLong(Exception):
    pass


@dataclass
class Prompt:
    messages: list[dict]
    estimated_tokens: int
    turns_included: int
    turns_dropped: int
    cards: list[dict]
    first: int = 0  # id of the first turn shown, where the next prompt begins too
    parts: dict[str, int] = field(default_factory=dict)  # estimated tokens of each kind of content
    ratio: float = 1.0  # real tokens for each estimated one


@dataclass(frozen=True)
class Share:
    """How much of its usual room each part gets."""

    lore: float = 1
    recall: float = 1
    absent: bool = True  # whole cards also for people who are only mentioned
    cards: float = 1
    summaries: float = 1


# When too little is left for the story itself, these are tried in order.
SHARES = (
    Share(), Share(lore=0.4), Share(lore=0), Share(lore=0, recall=0), Share(lore=0, recall=0, absent=False), Share(lore=0, recall=0, absent=False, summaries=0.5),
    Share(lore=0, recall=0, absent=False, summaries=0.5, cards=0.5), Share(lore=0, recall=0, absent=False, summaries=0, cards=0.2),
)
CROWDED = Share(cards=2)
STORY_SHARE = 0.25  # of the context: less story text than this counts as too little


def estimate_tokens(text: str) -> int:
    """Deliberately high. Ollama has no tokenizer endpoint, and overshooting only drops a turn early."""
    return math.ceil(len(text.encode("utf-8")) / 3.2) + 8


def voice(values: Values, name: str) -> str:
    tense = values["writing.tense"]
    return {
        "second": f'Write in second person, {tense} tense, and call the player\'s character "you".',
        "third": f"Write in third person, {tense} tense, and call the player's character {name} by name.",
        "first": f"Write in first person, {tense} tense, as {name}, the player's character.",
    }[values["writing.person"]]


def own_setting(story: dict) -> str:
    """What the story adds to its world. A world made from the story says the same already."""
    text, atlas = story["world"].strip(), story["atlas"]
    return "" if text in (atlas.head["summary"], atlas.cards.get("lore.setting", {}).get("description")) else text


def setting_parts(story: dict) -> list[tuple[str, str]]:
    player, atlas = story["player"], story.get("atlas")
    return [
        ("World and setting", "\n".join(x for x in (atlas.heading(setting=False), atlas.always(), own_setting(story)) if x) if atlas else story["world"]),
        ("Tone", story["tone"] or (atlas.head.get("tone", "") if atlas else "")),
        ("Player character", f"{player['name']}\n{player['description']}".strip()),
        # Kept here too, so the premise survives after the opening turn is trimmed.
        ("How the story began", story["opening"]),
    ]


def system_prompt(story: dict, values: Values, earlier: str = "") -> str:
    """Only what stays the same from turn to turn: Ollama reads everything after the first change again."""
    player = story["player"]
    parts = [
        NARRATOR.format(voice=voice(values, player["name"]), length=LENGTH[values["writing.reply_length"]]),
        *([SENSE] if values["writing.sense"] else []),
        RULES[story["rules_mode"]] + (f" {restrictions.STAKES[values['rules.difficulty']]}" if story["rules_mode"] == "none" else ""),
        restrictions.content(values),
    ]
    if values["bonds.on"]:
        parts.append(bonds.GUIDE)
        if values["bonds.quiet"]:
            parts.append(restrictions.QUIET)
    if values["writing.instructions"]:
        parts.append(f"The player's own instructions:\n{values['writing.instructions']}")
    for label, value in (*setting_parts(story), ("What happened since, before the part shown below", earlier)):
        if value.strip():
            parts.append(f"## {label}\n{value.strip()}")
    parts.append(restrictions.ADULTS_ONLY)
    return "\n\n".join(parts)


def talked_aside(turn: dict) -> bool:
    """A reply that wasn't story. Shown again to the model, it would lead to more of them."""
    versions = turn.get("versions") or []
    return bool(versions) and bool((versions[turn["active_version"]]["meta"] or {}).get("aside"))


def _as_message(turn: dict) -> dict:
    text = turn["text"]
    if turn["kind"] in ("opening", "narrator"):
        return {"role": "assistant", "content": text}
    if turn["kind"] == "say" and (lines := lines_of(turn)):
        said = "\n".join(f'My character says{" to " + x["name"] if x["to"] else ""}: "{x["text"]}"' for x in lines)
        return {"role": "user", "content": f"{said}\n(Each person spoken to answers in their own way, or visibly chooses not to.)"}
    if turn["kind"] == "say":
        return {"role": "user", "content": f'My character says: "{text}"'}
    if turn["kind"] == "story":
        return {
            "role": "user",
            "content": "The player writes this next part of the story. It has happened exactly so, even if it moves to "
            f"another place or time or brings in someone new. Carry on from it:\n{text}",
        }
    return {"role": "user", "content": f"My character's action: {text}"}


def _alternate(messages: list[dict], dropped: int) -> list[dict]:
    """Chat templates expect user/assistant to alternate, starting and ending with user."""
    out: list[dict] = []
    for message in messages:
        previous = out[-1]["role"] if out else None
        if message["role"] == "assistant" and previous != "user":
            filler = CONTINUE if out else (TRIMMED if dropped else BEGIN)
            out.append({"role": "user", "content": filler})
        elif message["role"] == "user" and previous == "user":
            out[-1] = {"role": "user", "content": out[-1]["content"] + "\n\n" + message["content"]}
            continue
        out.append(message)
    if not out:
        out.append({"role": "user", "content": BEGIN_FRESH})
    elif out[-1]["role"] == "assistant":
        out.append({"role": "user", "content": CONTINUE})
    return out


# Right after the player's action: far up in the instructions it is forgotten, above all once a few actions were refused.
LET_IT = (
    "\n(Which of the two is it?\n"
    "1. Something anyone could do or come across in such a place, such as crossing a stream, sheltering under a rock, picking berries, climbing a tower or camping among trees: it works. The stream, the rock or the trees are here "
    "or are reached after a short walk, even if they weren't told of before or were denied. Begin with the player doing it.\n"
    "2. A gain nobody has prepared: treasure, coins, a weapon, helpers, a power this character isn't known to have, or beating someone at a stroke: the player tries, and it comes to nothing. Show that in the story.\n"
    "A result that is already decided counts more than this. Don't mention these rules.)"
)
# Without dice there is a third kind, and nobody else decides it.
LET_IT_OR_NOT = LET_IT.replace("Which of the two is it?", "Which of the three is it?").replace("or beating someone at a stroke: ", "or beating a strong enemy at a stroke: ").replace(
    "A result that is already decided counts more than this. ",
    "3. Something that can go wrong, such as fighting, sneaking, lying, persuading, climbing or a daring leap: {luck} The price is something real that this passage shows: a wound, a thing lost or broken, an alarm, a worse position. Someone who can't fight doesn't beat an armed fighter. Never write about luck.\n")
# Left to itself, a storytelling model lets the hero win every time (10 of 10 tried). So the app says how luck stands; what the character is good at still decides.
LUCK = (
    "This time things go their way: what this character is good at or has prepared well works; what they are bad at or unprepared for still works only at a price.",
    "This time it is close: what this character is good at or has prepared well works, but at a price; what they are bad at or unprepared for fails.",
    "This time things go against them: what this character is good at or has prepared well works only at a high price; what they are bad at or unprepared for fails and gets them hurt. Name the wound and where on the body it is.",
)


def let_it_for(mode: str, story_id: str, turns: list[dict]) -> str:
    """The rule beside a deed. The same deed at the same point has the same luck, so a retry isn't a second throw."""
    if mode != "none":
        return LET_IT
    last = turns[-1]["text"] if turns else ""
    return LET_IT_OR_NOT.replace("{luck}", LUCK[zlib.crc32(f"{story_id}|{len(turns)}|{last}".encode()) % 3])


OWN_WORDS = (
    "\n(Whoever speaks now begins with something of their own: an answer, an objection, an offer or a question that carries the talk on. "
    "Nobody hands the player's words back, not one of them and in no other form, neither as a remark of its own nor with a question mark, and nobody weighs a word the player used. Don't mention these rules.)"
)
# The same for a question. Shorter than LET_IT, which the size is counted with.
ANSWER = (
    "\n(The player asked something. First check what the question takes for granted. If neither the notes nor the story tell of it, such as a death, a deed or a thing nobody mentioned, it isn't so: whoever was asked says that plainly, such as that there was no such letter, and doesn't explain it or add to it. Otherwise whoever was asked answers exactly that now, in this reply and in plain words: what they know, or openly that they don't know or won't say. Nobody knows what they weren't there for and weren't told; if only the player's character can know it, the character remembers it instead. They never ask the player to put the question again. "
    "If the question is what they want from the player, or why, they name the matter itself: what is to be done, for whom, and what happens otherwise. An open quest of theirs says it; what its objectives name is no secret any more. Don't mention these rules.)"
)

# For a question whose answer the player's own character has. "Whoever was asked answers" made bystanders answer, deny or invent it.
REMEMBER = (
    "\n(The player asks about something of their own. If the notes or the story tell it, their character knows it and remembers it now: the first sentence gives the plain answer, exactly as it stands there, for the memory is clear. "
    "Nobody else answers in their place, denies it or corrects it. Whoever is near may react afterwards, but only from what they were there for or were told. "
    "If neither the notes nor the story tell it, whoever was spoken to says what they can know, or openly that they don't know, and nothing about the past is made up. Don't mention these rules.)"
)
# The last of the notes, right before the player's words: the rule at the top is far away by then, and after those words other rules follow, which would bury them.
APART = (
    "\nWho knows what: What {name} read, thought, got in private or keeps secret is known only to {name} and whoever it came from. {others} did not read or hear it: nobody else brings it up, hints at it or guesses whom it came from until it is said aloud or shown to them. "
    "What {name} says aloud is heard, and they answer it from what they know themselves. Whoever was told a part knows only that part. If the notes say that one of them knows more, they keep it back as the notes say."
)
APART_SIGNS = re.compile(r"\b(?:letters?|notes?|messages?|messaged|texts?|texted|phones?|e-?mails?|writes|wrote|whisper\w*|earpiece|headset|earbuds?|telepath\w*|diary|journal|scrolls?|telegrams?|comlink|in private|privately|under (?:his|her|their|my|your) breath|in(?:to)? (?:my|your) (?:ear|head|mind)|to (?:myself|yourself)|secret\w*|secretly|I (?:think|wonder))\b", re.I)


def kept_apart(world: World, name: str, turns: list[dict]) -> str:
    """The reminder that the others don't know what only the player's character does, when it may matter: the last pages tell of a letter, a whisper
    or the like, something private is on record that somebody here doesn't know, or the player's character has a secret on their own card."""
    here = memory.awake_here(world)
    if not here or not turns or turns[-1]["kind"] not in ("do", "say", "story"):
        return ""
    hidden = any(f.kind == "private" and f.live and memory.EVERYONE not in f.known_by and {*here} - {*f.known_by} for f in world.facts.values())
    if not hidden and not world.player.secrets.strip() and not any(APART_SIGNS.search(t["text"]) for t in turns[-4:]):
        return ""
    others = "all who are there" if len(here) > 3 else " and ".join(here)
    return APART.replace("{name}", name).replace("{others}", others)


_OWN = re.compile(r"\b(?:I|me|my|mine|myself|we|us|our|ours)\b", re.I)
_OTHERS = re.compile(r"\b(?:you|your|yours|ye|thee|thou)\b", re.I)
_ASKS = re.compile(r"^(?:\W|\b(?:and|so|but|well|h+m+|wait|now|then|again|oh|tell me|to|from|for|with|in|at)\b)*(?:who|whom|whose|what|where|when|why|how|which|do|did|have|had|is|was|were)\b", re.I)  # "So we are there?" is said to somebody
_LEAVE = re.compile(r"(?:^|[.!,;:—-]\s*|\b(?:where|what|how|who)\s+)(?:can|may|could|might|shall|should|must|will|would|am)\s+(?:I|we)\b", re.I)  # wants leave, advice or what comes, not a memory
# What somebody else means or wants is theirs to answer: "Why me?", "What does she want from me?", "Greta, where is my horse?"
_THEIRS = re.compile(r"\bwhy\b(?! (?:do|does|did|is|are|was|were|have|has|am) (?:I|my)\b)|\b(?:want|need|expect|ask)(?:s|ed)?\b[^?]*\b(?:from|of|with) (?:me|us)\b|^\W*(?!(?:And|So|Well|But|Now|Wait|Then|Hm+|Oh|Ah|Yes|No|Okay|Ok|Tell|Damn)\b)[A-Z]\w+,", re.I)
_THINKS = re.compile(r"^\W*(?:I\s+)?(?:(?:stop|pause|sit down|close my eyes)\s+and\s+)?(?:try(?:ing)? to\s+)?(?:remember|recall|think back)\b(?!\s+(?:to|that)\b)", re.I)


def asks_own_memory(text: str) -> bool:
    """Is it about what the player's own character has done, been told or owns, and not put to somebody by "you"?"""
    if _THINKS.search(text) and not _OTHERS.search(text):
        return True
    asked = [s for s in re.findall(r"[^.!?]*\?", text) if _OWN.search(s) and _ASKS.search(s)]
    return bool(asked) and not _OTHERS.search(text) and not all(_LEAVE.search(s.strip()) or _THEIRS.search(s.strip()) for s in asked)


NOTES = """[Notes from the game, for you only. They are true now; trust them over older story text, and play returning people as their cards say. Clothes stay as given until the story changes them.]
{state}{facts}{recalled}
{length}
[End of the notes]

"""


def last_first(turns: list[dict]) -> int:
    """Where the text shown for the newest reply began."""
    for turn in reversed(turns):
        versions = turn.get("versions") or []
        if turn["kind"] == "narrator" and versions:
            first = (versions[turn["active_version"]]["meta"] or {}).get("first", 0)
            return next((i for i, t in enumerate(turns) if t.get("id") == first), 0) if first else 0
    return 0


MARGIN = 1.08


def measured(turns: list[dict], model: str) -> float:
    """How many tokens this model really counts for each estimated one, a little on the safe side. Learned from its newest replies in this story,
    because it depends on the model and on the language. 1 as long as there are none."""
    seen = []
    for turn in reversed(turns):
        version = (turn.get("versions") or [None])[turn.get("active_version") or 0]
        if turn["kind"] == "narrator" and version and version["model"] == model and (pair := (version["meta"] or {}).get("tokens")):
            seen.append(pair[1] / pair[0])
        if len(seen) == 8:
            break
    # In steps, so that the beginning of the prompt doesn't move for nothing.
    return min(1.5, max(0.5, math.ceil(max(seen) * MARGIN * 20 - 1e-6) / 20)) if seen else 1.0


def build_prompt(story: dict, values: Values, turns: list[dict], num_ctx: int, reserve: int, model: str = "") -> Prompt:
    """The setup and what happened earlier, the newest part of the story, and before the last message how things stand now."""
    ratio = measured(turns, model) if values["memory.measure"] else 1.0
    num_ctx, reserve = int(num_ctx / ratio), int(reserve / ratio)  # from here on, everything is counted in estimated tokens
    if not values["memory.share"]:
        prompt, _ = _build(story, values, turns, num_ctx, reserve, None)
    else:
        prompt = problem = None
        for share in SHARES:
            try:
                prompt, roomy = _build(story, values, turns, num_ctx, reserve, share)
            except SetupTooLong as exc:
                problem = exc
                continue
            if roomy:
                break
        if not prompt:
            raise problem
        if share == SHARES[0] and any(c["kind"] == "character" and c["form"] == "short" for c in prompt.cards):
            try:
                larger, roomy = _build(story, values, turns, num_ctx, reserve, CROWDED)
                if roomy and larger.turns_included >= prompt.turns_included:
                    prompt = larger
            except SetupTooLong:
                pass
    prompt.ratio = ratio
    return prompt


NOW_ROOM = 500  # letters


def now_note(values: Values) -> str:
    """The player's note for right now. It stands last, where it has the most effect, and isn't part of the story."""
    note = " ".join(values["writing.now"].split())[:NOW_ROOM]
    return f"\n\n(The player's note on how to write now. It is not something that happens or is said in the story, and you never mention it: {note})" if note else ""


def _build(story: dict, values: Values, turns: list[dict], num_ctx: int, reserve: int, given: Share | None) -> tuple[Prompt, bool]:
    """One way to share out the context, and whether it leaves enough for the story itself. Without `given`, the rooms are fixed."""
    share = given or SHARES[0]
    world, name = world_of(story), story["player"]["name"]
    # Cards go before old story text, but never crowd it out completely.
    state = story_brief({**story, "turns": turns}, world, min(int(values["world.card_budget"] * share.cards), num_ctx * 2 // 5), (values["party.join_at"], values["party.size"]), int(min(values["world.lore_budget"], num_ctx // 6) * share.lore), share.absent)
    behind = plan.notes(world, values, name, turns)
    if values["writing.fresh"]:
        names = [name, world.location, *(p.name for p in world.characters.values()), *(p.name for p in world.locations.values())]
        if often := plan.overused(memory.told(turns), names, turns[-1]["text"] if turns and turns[-1]["kind"] in ("do", "say", "story") else ""):
            behind += f"\nUsed often lately; leave out unless it matters now: {', '.join(often)}."
    turns, let_it = memory.told(turns), let_it_for(story["rules_mode"], str(story["id"]), turns)
    filler = estimate_tokens(CONTINUE)
    messages = [_as_message(t) for t in turns]
    # A "continue" line may have to go in front of a reply.
    costs = [estimate_tokens(m["content"]) + (filler if m["role"] == "assistant" else 0) for m in messages]
    setup = estimate_tokens(system_prompt(story, values)) + estimate_tokens(NOTES + LENGTH[values["writing.reply_length"]] + max(let_it, ANSWER, REMEMBER, key=len) + OWN_WORDS + (apart := kept_apart(world, name, turns) if values["memory.knowers"] else "") + state.text + behind + (for_now := now_note(values))) + estimate_tokens(TRIMMED) + filler
    budget = num_ctx - reserve
    if setup > budget:
        raise SetupTooLong(
            "The story setup alone doesn't fit in the context size. Shorten the setup or raise the "
            "model's context size in the settings."
        )
    room, start, earlier, recalled = budget - setup, 0, "", ""
    said = turns[-1]["text"] if turns and turns[-1]["kind"] in ("do", "say", "story") else ""
    before = next((t["text"] for t in reversed(turns) if t["kind"] in ("narrator", "opening")), "")
    telling = bool(turns) and turns[-1]["kind"] == "story"
    most = min(values["memory.facts_room"], room // 12) if values["memory.facts"] else 0
    facts, chosen = memory.lasting(world, said, most, name, before, telling, values["memory.knowers"]) if world.facts and most > 0 else ("", [])
    facts = facts and f"\nFacts to keep right, whatever older text says. {name} knows them; others only what they were there for or were told:\n{facts}"
    taken, roomy = estimate_tokens(facts) if facts else 0, True
    shown, known = state.text + facts, [c["name"] for c in chosen]
    if sum(costs) > room - taken:
        saved = {k: v["text"] for k, v in (story.get("memories") or {}).items()} if values["memory.summaries"] else {}
        aside = [int(min(values["memory.budget"], room // 8) * share.summaries), int(min(values["memory.recall"], room // 8) * share.recall)]  # kept free for what is remembered
        if given:  # what the summaries don't need yet goes to the story
            aside[0] = min(aside[0], sum(memory.tokens(t) for t in saved.values()) + 300)
        aside.append(most if world.facts else 0)
        roomy = room - sum(aside) >= min(sum(costs), num_ctx * STORY_SHARE)
        parts = memory.scenes(turns, min(memory.SCENE, max(1, room // 3)))
        start = memory.begin(costs, [b for _, b in parts], room - sum(aside), last_first(turns))
        reply = next((i for i in range(len(turns) - 1, -1, -1) if turns[i]["kind"] in ("narrator", "opening")), start)
        if reply < start and sum(costs[reply:]) <= room - sum(aside):
            start = reply  # the last reply is always shown
        if costs[start] > room:
            raise SetupTooLong(
                "The latest entry doesn't fit in the context size. Shorten it or raise the "
                "model's context size in the settings."
            )
        if saved:
            earlier = memory.recollect(saved, [memory.key_of(turns[a:b]) for a, b in memory.scenes(turns) if b <= start], aside[0])
        recalled = memory.recall(world, turns[:start], said, shown, aside[1], name, before, telling, known, found := [], story.get("near"))
        spare = room - taken - sum(costs[start:]) - estimate_tokens(earlier) - estimate_tokens(recalled)
        if spare < 0:  # the last entry is very long
            earlier = recalled = ""
            if sum(costs[start:]) + taken > room:
                facts, chosen, taken = "", [], 0
    elif said:  # all of the story is shown, but not every saved fact
        recalled = memory.recall(world, [], said, shown, min(int(values["memory.recall"] * share.recall), (room - taken - sum(costs)) // 2), name, before, telling, known, found := [], story.get("near"))
    out = [{"role": "system", "content": system_prompt(story, values, earlier)}, *_alternate(messages[start:], start)]
    if not recalled:
        found = []
    if recalled:
        recalled = f"\nFrom earlier, because it may be meant now:\n{recalled}"
    # A question beside something the player does leaves the deed its own rule.
    own = bool(turns) and (turns[-1]["kind"] == "say" or turns[-1]["kind"] == "do" and (_THINKS.search(said) or re.fullmatch(r"[^.!?;]*\?\s*", said))) and asks_own_memory(said)
    if own:
        out[-1]["content"] += REMEMBER
    elif turns and asks(turns[-1]["kind"], turns[-1]["text"]):
        out[-1]["content"] += ANSWER
    elif turns and turns[-1]["kind"] == "do":
        out[-1]["content"] += let_it
    if turns and turns[-1]["kind"] in ("do", "say") and values["writing.sense"] and not own:
        out[-1]["content"] += OWN_WORDS
    out[-1]["content"] += for_now
    out[-1] = {"role": "user", "content": NOTES.format(state=state.text + behind, facts=facts, recalled=recalled + apart, length=LENGTH[values["writing.reply_length"]]) + out[-1]["content"]}
    used = setup + taken + sum(costs[start:]) + (estimate_tokens(earlier) if earlier else 0) + (estimate_tokens(recalled) if recalled else 0)
    setting = sum(estimate_tokens(f"## {label}\n{value.strip()}") - 8 for label, value in setting_parts(story) if value.strip())
    kinds = {"world": setting + state.lore, "cards": memory.tokens(state.text + behind) - state.lore, "memories": taken + sum(estimate_tokens(x) for x in (earlier, recalled) if x), "story": sum(costs[start:])}
    kinds = {"rules": max(0, used - sum(kinds.values())), **kinds}
    return Prompt(out, used, len(turns) - start, start, [*state.sent, *chosen, *found], turns[start].get("id", 0) if start else 0, kinds), roomy
