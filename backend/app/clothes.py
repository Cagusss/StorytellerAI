"""What people wear, apart from what they look like.

A card has three fields for it: `looks` is the body and stays, `usual_clothes` is what they normally wear, and `wears` is what they
have on now. An empty `wears` means the usual clothes. world.py follows the changes after every reply; `apart` splits the cards from
the time when looks and clothes were one text.
"""
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .rules import ask_for_everything

# Signs that a text about someone's looks speaks of clothes too, in any kind of world.
GARMENT = re.compile(
    r"\b(?:wear(?:s|ing)?|wore|worn|dressed|clad|cloth(?:es|ing)|garments?|garb|attire|outfits?|costumes?|uniforms?|livery|armou?r(?:ed)?|chainmail|mail|plate|breastplate|gambeson|pauldrons?|"
    r"coats?|greatcoat|overcoat|longcoat|trenchcoat|jackets?|cloaks?|cloaked|capes?|mantle|robes?|robed|gowns?|dress(?:es)?|shirts?|t-shirt|blouses?|tunics?|vests?|waistcoats?|sweaters?|jumpers?|"
    r"hoodies?|cardigans?|doublets?|jerkins?|bodices?|corsets?|trousers|pants|jeans|breeches|leggings|shorts|skirts?|kilts?|suits?|jumpsuits?|spacesuits?|bodysuits?|overalls|coveralls|"
    r"aprons?|cassocks?|habits|vestments|toga|saris?|kimonos?|sarongs?|ponchos?|hakama|loincloths?|veils?|veiled|shawls?|scar(?:f|ves)|hoods?|hooded|hats?|caps?|bonnets?|turbans?|helmets?|helms?|"
    r"masks?|masked|goggles|gloves?|gauntlets?|bracers?|boots?|shoes?|sandals?|slippers|stockings|socks|heels|belts?|sash|sashes|neckties?|bow tie|leathers?|silks?|furs|linen|wool|woollen|velvet|"
    r"rags|finery)\b", re.I)
# Words that show clothes coming off or being lost.
OFF = re.compile(
    r"\b(?:off|out of|remov\w*|undress\w*|disrob\w*|undo\w*|undid|unbutton\w*|unbuckl\w*|unlac\w*|unfasten\w*|unclasp\w*|unzip\w*|untie\w*|unwrap\w*|shrug\w*|slip\w*|slid\w*|strip\w*|shed\w*|peel\w*|"
    r"pull\w*|tug\w*|kick\w*|toss\w*|throw\w*|threw|drop\w*|discard\w*|hang\w*|hung|fold\w*|give\w*|gave|handed|hands (?:over|him|her|them)|lend\w*|lent|wrap\w*|drap\w*|laid|leav\w*|left|lose\w*|losing|lost|without|gone|"
    r"tear\w*|tore|torn|rip\w*|burn\w*|ruin\w*|snatch\w*|take\w*|took|stole\w*|steal\w*|swap\w*|chang\w*|trad\w*)\b", re.I)
NOTHING = re.compile(r"(?:completely |fully |entirely |stark )?(?:nothing(?: at all)?|naked|nude|unclothed|undressed|no clothes(?: at all)?)", re.I)
USUAL = re.compile(r"(?:(?:are |is )?back (?:in|into|to) )?(?:(?:his|her|their|its|the|your|my) )?(?:own )?(?:usual|normal|regular|ordinary|everyday|own)"
                   r"(?: (?:clothes|clothing|outfit|attire|dress|garb|gear|wear|things|ones))?(?: again)?", re.I)
SMALL = {"the", "and", "with", "has", "have", "his", "her", "hers", "their", "its", "who", "that", "which", "she", "they", "him", "them", "are", "was", "were", "over", "under", "but", "both", "also",
         "wear", "wears", "wearing", "worn", "wore", "dressed", "clad", "usually", "normally", "often", "always", "mostly", "clothes", "clothing", "person", "one", "for", "from", "into", "some"}
LONGEST = 200  # characters for what somebody wears


def content(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if len(w) > 2 and w not in SMALL}


def worn(card) -> str:
    """What someone has on now."""
    return card.wears or card.usual_clothes


def mixed(card) -> bool:
    """Do the looks still speak of clothes, which may be old ones?"""
    return bool(card.looks and card.clothes_apart != "yes" and GARMENT.search(card.looks))


def told(card) -> tuple[str, str]:
    """(what to call the clothes, the clothes) for the models. Only one of the two is ever told, or they get mixed."""
    return ("Wears now", card.wears) if card.wears else ("Usual clothes", card.usual_clothes)


def looks_label(card) -> str:
    return "Looks (clothes in this are old ones)" if card.wears and mixed(card) else "Looks"


def bodily(text: str) -> str:
    """A look without the clothes in it, as well as code can tell."""
    kept = []
    for part in re.split(r"(?<=[.,;!?])\s+", " ".join(text.split())):
        if found := GARMENT.search(part):
            before = list(re.finditer(r"\b(?:wearing|wears|dressed|clad|cloaked|in|with|under|and)\b", part[:found.end()], re.I))
            part = part[:before[0].start()].rstrip(" ,;") if before else ""
            if len(content(part)) < 1:
                continue
            part += "."
        kept.append(part)
    return " ".join(kept).strip(" ,;")


def understood(said: str, quote: str, card, passage: str) -> str | None:
    """What a card should say after the helper reported `said`. None: nothing changed. An empty text: the usual clothes.
    Raises ValueError with the reason when the passage doesn't bear it out."""
    said = re.sub(r"^(?:now )?(?:wearing|wears|dressed in|clad in)\s+", "", " ".join(said.split()).strip(" ."), flags=re.I)
    if not said:
        return None
    now = worn(card)
    if USUAL.fullmatch(said) or (card.usual_clothes and content(said) == content(card.usual_clothes)):
        return "" if card.wears else None
    if NOTHING.fullmatch(said):
        return None if card.wears == "nothing" else "nothing"
    known = content(f"{now} {card.looks if mixed(card) else ''}")
    text = {w[:5] for w in content(passage)}
    # Models like to complete an outfit. What neither the card nor the passage has is left out.
    parts = [p for p in re.split(r"\s*[,;]\s*(?:and\s+)?", said) if any(w in known or w[:5] in text for w in content(p))]
    said = ", ".join(parts)
    if not content(said):
        raise ValueError("isn't in the passage")
    if content(said) == content(now):
        return None
    if content(said) < content(now) and not OFF.search(around(quote, passage)):
        return None  # only part of it was mentioned
    return said if len(said) <= LONGEST else said[:LONGEST].rsplit(",", 1)[0].rstrip(" ,") if "," in said[:LONGEST] else said[:LONGEST].rsplit(" ", 1)[0]


def around(quote: str, passage: str) -> str:
    """The sentences the quote is from."""
    wanted = content(quote)
    return " ".join([quote, *(s for s in re.split(r"(?<=[.!?])\s+|\n+", passage) if wanted and len(content(s) & wanted) * 2 > len(wanted))])


# --- splitting an old card ---

SPLITTER = """You split a text about a person into two texts: their body, and their clothes.

- body: everything about the body: sex, race, age, build, skin, hair, face, eyes, scars, tattoos, posture, voice.
- clothes: everything they wear or carry on them: clothes, armor, shoes, headwear, jewelry, glasses, weapons.
- Use the words of the text. Every detail goes into exactly one of the two. Leave nothing out, add nothing, and explain nothing.
- If the text has nothing about one of them, leave that one empty."""


def shape_for(old: str) -> type[BaseModel]:
    """The answer to the splitter, which only counts when nothing was lost or invented."""

    class Apart(BaseModel):
        model_config = ConfigDict(json_schema_extra=ask_for_everything)

        body: str = Field("", description="The body only, in the words of the text")
        clothes: str = Field("", description="What they wear and carry, in the words of the text")

        @model_validator(mode="after")
        def whole(self):
            self.body, self.clothes = (" ".join(t.split()) for t in (self.body, self.clothes))
            had, has = content(old), content(f"{self.body} {self.clothes}")
            if gone := had - has:
                raise ValueError(f"these words of the text are missing: {', '.join(sorted(gone)[:12])}")
            if new := has - had:
                raise ValueError(f"these words are not in the text: {', '.join(sorted(new)[:12])}")
            return self

    return Apart


def split(card, idea: dict) -> bool:
    """Puts the two texts on a card that still has the old one. Doing it twice changes nothing."""
    if card.looks != idea["old"] or card.clothes_apart == "yes" or (idea["failed"] and card.clothes_apart == "failed"):
        return False
    if idea["failed"]:
        card.clothes_apart = "failed"
        return True
    from .atlas import mark
    seed = getattr(card, "seed", {})
    follows = seed.get("looks") == mark(card.looks)
    card.looks, card.clothes_apart = idea["looks"], "yes"
    own = getattr(card, "own", [])
    if idea["clothes"]:
        if not card.usual_clothes:
            card.usual_clothes = idea["clothes"]
        elif "looks" in own or not hasattr(card, "own"):  # the player's own words are never dropped
            if content(idea["clothes"]) - content(card.usual_clothes):
                card.usual_clothes += f"; {idea['clothes']}"
        if "looks" in own and "usual_clothes" not in own:
            own.append("usual_clothes")
    if follows:  # still the text of its card in the world, only in two pieces
        card.split_from = seed["looks"]
        card.seed = {**seed, "looks": mark(card.looks), "usual_clothes": mark(card.usual_clothes)}
    return True
