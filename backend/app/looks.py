"""Lasting changes of the body: a shave, a haircut, a new scar.

`looks` on a card is the body. The story changes it seldom, so what the helper reports counts only when the passage bears it out.
The answer is merged with the looks on record piece by piece, because small models leave out what they weren't thinking of.
"""
import re

from .clothes import around, content
from .restrictions import GARMENT

# Words that show a body changing for good.
CHANGE = re.compile(
    r"\b(?:shav\w*|shorn|shear\w*|cut|cuts|cutting|crop\w*|trim\w*|chop\w*|hack\w*|snip\w*|lop\w*|razor|dye\w*|bleach\w*|colou?r(?:s|ed)|grow\w*|grew|scar(?:s|red|ring)?|tattoo\w*|inked|brand(?:s|ed|ing)|"
    r"pierc\w*|los(?:es?|t|ing)|missing|gone|no longer|sever\w*|goug\w*|amputat\w*|ripp?(?:s|ed)|tor[en]|tears|put out|puts out|burn\w*|melt\w*|sprout\w*|transform\w*|become\w*|became|aged?|heal\w*|"
    r"turn\w* (?:in|to|into|white|gr[ae]y|black|silver|blue|green|red|gold\w*)|chang\w*|fell out|falls? out|knock\w*|regrow\w*|replac\w*|wither\w*)\b", re.I)
# Not part of the body, or gone by tomorrow.
PASSING = re.compile(
    r"\b(?:wet|damp|soak\w*|drip\w*|mud\w*|dirt\w*|dust\w*|soot\w*|blood\w*|bleed\w*|sweat\w*|tear-?stained|tears|pale|paler|flush\w*|blush\w*|smil\w*|grin\w*|frown\w*|angry|sad|tired|exhausted|weary|nervous|"
    r"dishevel\w*|tousl\w*|messy|windblown|wounds?|wounded|gash\w*|bruis\w*|swollen|bandag\w*|stitch\w*|fresh|fake|false|wigs?|make-?up|painted|glued|disguis\w*|standing|sitting|kneeling|lying|leaning|crouching)\b", re.I)
FIXED = {"man", "woman", "boy", "girl", "male", "female", "lady", "gentleman", "human", "elf", "elven", "half-elf", "dwarf", "dwarven", "orc", "years", "year", "old", "young", "aged", "age"}
DISGUISE = re.compile(r"\b(?:false|fake|wigs?|glued|disguis\w*|masks?|make-?up|costume|illusion\w*|glamou?r)\b", re.I)
# What the words of one piece are about. A change of the one leaves the others alone.
FEATURES = {
    "beard": re.compile(r"\b(?:beard\w*|mustache\w*|moustache\w*|stubbl\w*|sideburns|goatee|whisker\w*|clean-?shaven|clean shaven|unshaven|shaven?|shaved|shaves|shaving)\b", re.I),
    "hair": re.compile(r"\b(?:hair\w*|braid\w*|curl\w*|locks|ponytail|pigtails|bald\w*|mane|fringe|bangs|tresses|mohawk|dreadlocks|(?:shaved?|shaven|shaves) (?:\w+ )?(?:head|scalp)|head (?:is )?shaved)\b", re.I),
    "eyes": re.compile(r"\b(?:eyes?|eyed|eyepatch)\b", re.I),
}
SAID = re.compile(r"[^\w\s]")
LONGEST = 400


def _pieces(text: str) -> list[str]:
    return [p for p in (p.strip(" .") for p in re.split(r"\s*[,;.]\s+(?:and\s+)?|\s+(?:and|with)\s+(?:an?\s+)?", " ".join(text.split()))) if content(p)]


def _features(text: str) -> set[str]:
    found = {name for name, words in FEATURES.items() if words.search(text)}
    if "beard" in found and "hair" in found and not re.search(r"beard|m(?:o)?ustache|stubbl|goatee|whisker|sideburn|clean.?shaven", text, re.I):
        found.discard("beard")  # a shaved head
    return found


def understood(said: str, quote: str, card, passage: str) -> tuple[str, str] | None:
    """(the whole looks after what the helper reported, what of the old ones is gone). None: nothing changed.
    Raises ValueError with the reason when the passage doesn't bear it out."""
    said, now = " ".join(said.split()).strip(), card.looks
    if not content(said) or content(said) <= content(now) and not content(now) - content(said):
        return None
    shown = around(quote, passage)
    if not CHANGE.search(shown) or DISGUISE.search(shown):
        raise ValueError("isn't a lasting change in the passage")
    stems = {w[:4] for w in content(passage)}
    had, touched = content(now), _features(shown)

    def new(piece: str) -> bool:
        """Does the passage show this piece, and may it go on the card?"""
        words = content(piece) - had
        if not words:
            return False
        if PASSING.search(" ".join(words)) or GARMENT.search(piece) and not GARMENT.search(now) or words & FIXED:
            return False
        return bool(_features(piece) & touched) or any(w[:4] in stems for w in words)

    pieces, before = _pieces(said), _pieces(now)
    fresh = [p for p in pieces if new(p)]
    # Pieces about what has changed may go. All others stay, whether the helper repeated them or not.
    kept, gone = [], []
    replaced = {f for p in fresh for f in _features(p)} | (touched if content(said) & had else set())
    near = {w[:4] for w in content(shown)}
    for piece in before:
        words = content(piece)
        lost = words - content(said)
        if not lost:
            continue
        features = _features(piece)
        if features & replaced if features else words & lost and any(w[:4] in near for w in words) and len(lost) * 2 >= len(words) and bool(content(said) & had):
            gone.append(piece)
        else:
            kept.append(piece)
    if not fresh and not gone:
        if content(said) - had:
            raise ValueError("isn't in the passage")
        return None
    whole = pieces == [p for p in pieces if p in fresh or not content(p) - had] and not kept
    if whole:
        text = said
    else:
        stays = [p for p in before if p not in gone]
        text = ", ".join([*stays, *(p for p in fresh if p not in stays)])
    text = text.strip(" ,;")
    if len(text) > LONGEST:
        text = text[:LONGEST].rsplit(",", 1)[0]
    if not text or content(text) == had:
        return None
    return text, ", ".join(sorted(had - content(text)))
