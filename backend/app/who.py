"""Who someone is: the facts that never change with the story (race, sex, age), and whether they have a name yet."""
import re

# Kinds of people a card may mention in its text. Words with a common second meaning, such as giant, are left out.
RACES = ("half-elf", "half-orc", "half-drow", "drow", "drider", "elf", "eladrin", "dwarf", "duergar", "halfling", "gnome", "human", "orc", "hobgoblin", "goblin", "bugbear",
         "kobold", "tiefling", "dragonborn", "aasimar", "goliath", "tabaxi", "lizardfolk", "kenku", "genasi", "firbolg", "tortle", "githyanki", "githzerai", "changeling",
         "warforged", "incubus", "succubus", "vampire", "werewolf", "ogre", "troll", "centaur", "satyr", "merfolk", "mermaid", "catfolk", "ratfolk", "leshy", "dhampir",
         "twi'lek", "wookiee", "rodian", "zabrak", "togruta", "mon calamari", "duros", "trandoshan", "chiss", "ewok", "jawa", "droid", "android", "cyborg", "robot")
_RACE = re.compile(rf"\b({'|'.join(map(re.escape, sorted(RACES, key=len, reverse=True)))})\b", re.I)
_SEX = re.compile(r"\b(?:(female|woman|girl|lady|she|her|hers|herself)|(male|man|boy|gentleman|he|him|his|himself))\b", re.I)


# What people are called while nobody knows their name, besides the races.
_ROLES = set("""woman man girl boy child lady gentleman elder stranger traveler traveller figure person guard guardsman soldier warrior knight captain general officer commander scout
 ranger hunter archer mage wizard sorcerer sorceress warlock witch priest priestess cleric monk nun acolyte bard druid rogue thief bandit pirate smuggler assassin mercenary merchant trader vendor
 shopkeeper innkeeper barkeep bartender barmaid tavernkeeper servant maid butler cook baker miller smith blacksmith farmer fisherman ferryman sailor pilot mechanic driver messenger courier clerk
 scholar scribe librarian healer doctor nurse prisoner slave beggar noble nobleman noblewoman king queen prince princess lord leader chief sergeant lieutenant trooper stormtrooper
 old young tall short small big large thin fat lean scarred bearded hooded cloaked masked blind wounded first second third other deep dark high wood""".split())


def descriptive(name: str) -> bool:
    """"old ferryman", "Drow woman" or "Unnamed drow (first)": what someone is called until their name comes up."""
    name = name.strip()
    words = name.split()
    known = lambda w: w.casefold() in _ROLES or w.casefold() in RACES  # noqa: E731
    if words and known(words[0]) and all(known(w) or w.islower() for w in words):
        return True
    return name[:1].islower() or bool(re.match(r"(the|an?|unnamed|unknown|nameless|unidentified)\b", name, re.I)) or "(" in name


def guess(person) -> None:
    """Fill in race and sex where the card's own words say them. What the player wrote or cleared stays."""
    said = [person.name, *person.aliases, person.looks, person.about, person.role]
    if not person.race and "race" not in person.own:
        person.race = next((m[1].lower() for t in said if (m := _RACE.search(t))), "")
    if not person.sex and "sex" not in person.own:
        person.sex = next(("female" if m[1] else "male" for t in [*said, person.personality] if (m := _SEX.search(t))), "")


def differ(a, b) -> bool:
    """Can these two not be the same person?"""
    return any(x and y and x.casefold() != y.casefold() for x, y in ((a.race, b.race), (a.sex, b.sex)))


def outline(person: dict) -> str:
    """"female drow", for a picture."""
    return " ".join(x for x in (person.get("sex"), person.get("race")) if x)


def in_words(text: str) -> str:
    """The same from a free description, such as the player's own."""
    race, sex = _RACE.search(text), _SEX.search(text)
    return " ".join(x for x in ("" if not sex else "female" if sex[1] else "male", race[1].lower() if race else "") if x)


def told_name(old: str, summary: str, passage: str, taken: set[str]) -> str:
    """The name in "Vael whispered…" or "He revealed his name, Vael", when the card still says "Unnamed warlock".

    Models often use a new name in their notes and forget to report it. `taken` holds words that belong to others.
    """
    found = re.search(r"\bnames?(?: is| as|,|:)+ ([A-Z][\w'’-]+)", summary) or re.search(r"\b(?:him|her|them)sel(?:f|ves) as ([A-Z][\w'’-]+)", summary)
    said = bool(found)
    found = found or re.match(r"([A-Z][\w'’-]+)", summary)
    if not found:
        return ""
    name = re.sub(r"['’]s$", "", found[1])
    word = name.casefold()
    if len(name) < 3 or word in taken or word in re.findall(r"\w+", old.casefold()):
        return ""
    # A real name is never written small. Unless the note says it is one, it must also stand inside a sentence, where other words have no capital.
    if re.search(rf"\b{re.escape(name.lower())}\b", passage) or not re.search(("" if said else r"[\w,;] ") + rf"\b{re.escape(name)}\b", passage):
        return ""
    return name
