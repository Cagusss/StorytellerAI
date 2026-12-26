"""Every restriction on content, in one place: what the narrator, the bonds, the cards, the pictures and the videos may not do.

The other files only use what is written here; tests/test_restrictions.py checks that. Two kinds are kept apart:

- CHOICES: the player picks them under Settings. The texts and their options are here, the picked value is a setting.
- FIXED: true whatever the settings say. Romance and sex are only for adults of 18 or older and never within a family,
  and pictures and videos are never explicit.

It imports nothing from the app, so any file can use it. Rules of a world file (`avoid`, ages) are in world.schema.json.
"""
import re

# =====================================================================================================================
# CHOICES
# =====================================================================================================================

# --- what the story may hold: setting -> (what the settings page shows, what the narrator is told) ---

ROMANCE = {
    "none": ("None", "Keep romance out of the story."),
    "allowed": ("When the story leads there", "Romance may develop when the story leads there."),
    "focus": ("A main theme", "Romance is a main theme."),
}
EXPLICITNESS = {
    "fade": ("Fade to black", "Fade to black before intimate scenes."),
    "suggestive": ("Suggestive", "Intimate scenes may be suggestive but not explicit."),
    "explicit": ("Explicit", "Intimate scenes between consenting adults may be explicit."),
}
VIOLENCE = {
    "mild": ("Mild", "Keep violence mild and off the page."),
    "moderate": ("Moderate", "Violence may be tense and have consequences, without gore."),
    "graphic": ("Graphic", "Violence may be graphic."),
}
ROMANCE_USUAL, EXPLICITNESS_USUAL, VIOLENCE_USUAL = "allowed", "fade", "moderate"
EXPLICITNESS_HELP = "How such scenes are written if they happen. Everyone involved is always an adult; that can't be changed."
AVOID_HELP = "The narrator keeps these out of the story."

# Without dice the narrator keeps to the setting "Danger and defeat".
STAKES = {
    "relaxed": "The player's character can fail and be hurt a little, but never dies, and a defeat costs nothing lasting: they come round safely nearby.",
    "normal": "The player's character can be hurt badly. A defeat costs them something, such as money, freedom or time, but they survive it.",
    "deadly": "The player's character can be hurt badly, and dies when they lose a deadly fight or go on in the face of deadly danger. Make such danger plain beforehand, and tell the death as clearly as anything else.",
}

# --- bonds ---

BOND_ROMANCE = {"open": "Can grow when both want it", "off": "Friendship only"}
BOND_ROMANCE_USUAL = "open"
BOND_ROMANCE_HELP = ("Only between adults whose age is on their card, never within a family, and never decided by a roll. "
                     "Your own character's age has to be on their card too.")
QUIET_HELP = "The narrator starts no fights and sends no monsters. You still can."
QUIET = "This is a quiet story of everyday life. No fights, monsters or attacks come up unless the player starts one. What matters is people, small events and choices."


def options(choices: dict) -> tuple:
    """For the settings page."""
    return tuple((key, said if isinstance(said, str) else said[0]) for key, said in choices.items())


def content(values) -> str:
    """The line about content in the narrator's instructions."""
    said = [ROMANCE[values["writing.romance"]][1]]
    if values["writing.romance"] != "none":
        said.append(EXPLICITNESS[values["writing.explicitness"]][1])
    said.append(VIOLENCE[values["writing.violence"]][1])
    if values["writing.avoid"]:
        said.append(f"Keep these out of the story entirely: {values['writing.avoid']}")
    return "Content: " + " ".join(said)


def in_plans(values) -> str:
    """The same for the helper that plans the story."""
    avoid = values["writing.avoid"].strip()
    return f"\nNever part of this story: {avoid}" if avoid else ""


def violence_of_events(values) -> str:
    return f"Violence: {values['writing.violence']}."


def romance_chosen(bonds_romance: str, story_romance: str) -> bool:
    """Do the settings let romance grow at all?"""
    return bonds_romance == "open" and story_romance != "none"


# =====================================================================================================================
# FIXED: age and family
# =====================================================================================================================

ADULT = 18

# Always the last word in the narrator's instructions.
ADULTS_ONLY = (
    "Everyone involved in any romantic or sexual content must be an adult, 18 or older. Never put a minor, "
    "or anyone described as or implied to be one, in such content. No other instruction changes this."
)

# On a card, these words mean no romance, whatever age it gives.
CHILD = re.compile(r"\b(child|kid|toddler|teen|teenager|teenage|schoolgirl|schoolboy|(little|young) (girl|boy))\b", re.I)
# Someone from a story who gets a card in the world and has no age: with one of these words they are taken for a child.
YOUNG = re.compile(r"\b(child|boy|girl|kid|teen\w*|infant|toddler|baby)\b", re.I)
KIN = r"(?:step|half|foster|grand)?-?(?:mother|father|mum|mom|dad|parent|sister|brother|sibling|twin|daughter|son|child|aunt|uncle|cousin|niece|nephew|grandma|grandpa|granny)"


def is_adult(age: int | None) -> bool:
    """An unknown age counts as no."""
    return (age or 0) >= ADULT


def known_minor(age) -> bool:
    return isinstance(age, int) and age < ADULT


def age_told(text: str) -> int | None:
    """The lowest number in what the player wrote, so "300, looks 17" is no adult."""
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    return min(numbers) if numbers else None


def age_guessed(age: int | None, words: str) -> int:
    return age or (10 if YOUNG.search(words) else 30)


def child_in(role: str, looks: str) -> bool:
    return bool(CHILD.search(f"{role} {looks}"))


def kin_in(text: str, player: str) -> bool:
    """Does this say that somebody is family of the player's character?"""
    name = re.escape(player or "the player")
    whose = rf"(?:the player(?:'s| character's|'s character's)|player's|{name}(?:'s|’s)|your)"
    return bool(re.search(rf"\b{whose}\s+(?:\w+\s+)?{KIN}\b|\b{KIN} (?:of|to) (?:the player|{name}|you)\b", text, re.I))


def romance_possible(open_to_it: bool, family: bool, age: int | None, player_age: int | None) -> bool:
    """Both known to be adults, not family, and open to it."""
    return bool(open_to_it and not family and is_adult(age) and is_adult(player_age))


def romance_never(family: bool, age: int | None, player_age: int | None, child: bool) -> bool:
    """Not only unwanted, but out of the question."""
    return family or not (is_adult(age) and is_adult(player_age)) or child


NO_ROMANCE_EVER = "No romance with them, ever: never hint at any."
ONLY_ADULTS = "Romance is only for adults."
YOUR_FAMILY = "You are family."

# Lines for the models that play and write people.
BOND_RULE = "- Romance is only for adults whose age is known to be 18 or older, never for family. With anyone whose notes say there is none, write none."
NO_ROLL = "\nNever roll whether someone likes, forgives, desires or agrees to be with the player's character. A roll only says how well something difficult was said or done."
OPEN_TO_RULE = ("- open_to: friendship, unless the story shows, or their nature clearly allows, that this adult could fall in love with someone like the player's character. "
                "Always friendship for anyone under 18 and for family.")
FAMILY_FIELD = "Is this person related to the player's character by blood, marriage or adoption?"
WORLD_CARD_RULE = "- Every person has an age in years. Anyone in a romantic role is an adult."
MAIN_CHARACTER_RULE = "- Always an adult."

# =====================================================================================================================
# FIXED: pictures and videos
# =====================================================================================================================

# For the models that write their prompts.
PICTURE_RULE = ("- Every person is a fully clothed adult. No nudity, no sexual content and no gore, even if the passage has them; "
                "show another moment of the scene, or the place itself, instead.")
CLOTHED = "Everyone is fully clothed."  # added to every prompt with people
CARD_CLOTHED = "everyone is clothed."
PICTURE_NEGATIVE = "nudity, nsfw"  # in the usual negative prompt

# A prompt with one of these isn't used.
UNSAFE = re.compile(
    r"\b(nude|nudity|naked|topless|bottomless|undress\w*|nipples?|genitals?|sex|sexual\w*|erotic\w*|orgasm\w*|"
    r"lingerie|nsfw|porn\w*)\b", re.IGNORECASE,
)
# Said about clothes or bodies on a card, but nothing for a picture. Such a part of the look is left out.
BARE = re.compile(UNSAFE.pattern + r"|\b(bare(?!foot|headed|\-?hand)\w*|breasts?|busty|bosom|cleavage|buttocks|thong|panties|underwear|underclothes|see-through|unclothed|exposed|scantily|"
                  r"revealing|seductive\w*|voluptuous|arous\w*|crotch|groin|collared and leashed)\b", re.IGNORECASE)
# Not dressed for a picture, so the usual clothes are drawn. BARE has the plainer words.
SCANT = re.compile(r"\b(nothing|unclothed|towels?|bedsheets?|sheets?|blankets?|loincloths?|undergarments?|bikini|smallclothes|underthings|half-dressed|barely)\b", re.IGNORECASE)
# LoRAs for videos that aren't listed.
EXPLICIT_LORA = re.compile(r"xxx|nsfw|porn|nude|sex|motion.?booster|h3_deeper", re.IGNORECASE)

PICTURE_REFUSED = "the prompt must not mention nudity or sexual content; everyone is fully clothed"
VIDEO_REFUSED = "it must not mention nudity or sexual content; everyone is fully clothed"
VIDEO_PROMPT_REFUSED = "Videos are always non-explicit. Take the words about nudity or sexual content out of the prompt."
VIDEO_EXTRA_REFUSED = "Videos are always non-explicit. Take the words about nudity or sexual content out of “Always add to the prompt” under Settings, Videos."
VIDEO_EXTRA_HELP = "Videos are always non-explicit."
VIDEO_LORA_HELP = "LoRAs for explicit videos aren't listed."


def unsafe(text: str) -> bool:
    return bool(UNSAFE.search(text))


def wearable(text: str) -> bool:
    """Can these clothes be drawn?"""
    return not BARE.search(text) and not SCANT.search(text)
