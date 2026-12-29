"""What enemies fight with, read from the story's own sentences, so that a guard with a blaster pistol does its damage. No model is asked."""
import re
from functools import lru_cache

from .systems import engine
from .world import plain

LEFT = re.compile(r"\b(?:drops?|dropped|loses?|lost|without|no|broken|empty|disarms?|disarmed|throws? (?:away|down|aside)|clatters?|puts? away)\b")
HOLDS = r"(?:with|has|have|had|hold(?:s|ing)?|held|rais(?:es?|ed|ing)|carr(?:y|ies|ied|ying)|draws?|drew|drawing|drawn|fir(?:es?|ed|ing)|swings?|swung|swinging|wield(?:s|ed|ing)?|levels?|levell?(?:ed|ing)|aim(?:s|ed|ing)?|clutch(?:es|ed|ing)?|" \
    r"brandish(?:es|ed|ing)?|grip(?:s|ped|ping)?|grab(?:s|bed|bing)?|lift(?:s|ed|ing)?|heft(?:s|ed|ing)?|unsling(?:s|ing)?|unslung|pulls?|pulled|pulling|point(?:s|ed|ing)?|thrusts?|thrusting|slash(?:es|ed|ing)?|readies|readied|armed|bearing|nocks?)"
SAME = re.compile(r"^(?:he|she|they|it|his|her|their|its|both)\b")
BREAK = re.compile(r"(?<=[.!?…\n])[\"'”’)]*\s+")
YOU = re.compile(r"\b(?:you|your|yours|i|my)\b")


@lru_cache(maxsize=None)
def known(module) -> tuple[re.Pattern, dict[str, str]]:
    """The names of all weapons somebody can fight with, longest first."""
    names = {plain(n): ref for n, ref in module.weapon_names().items()}
    return re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?:e?s)?\b"), names


def carried(module, text: str) -> str:
    """The weapon in a description of somebody, or in the name of a thing."""
    pattern, names = known(module)
    found = pattern.search(plain(text))
    return names[found[1]] if found and not LEFT.search(plain(text)) else ""


def seen(module, name: str, story: str, others=()) -> str:
    """The last weapon the story puts into this enemy's hands. "The guard fires his blaster pistol", but not "you aim your rifle at the guard"."""
    pattern, names = known(module)
    words = re.sub(r" \d+$", "", plain(name)).split()
    if not words:
        return ""
    call = "|".join(re.escape(w) for w in dict.fromkeys([" ".join(words), words[-1]]))
    who = re.compile(rf"\b(?:{call})(?:e?s)?\b")
    rest = [re.compile(rf"\b{re.escape(plain(o).split()[-1])}(?:e?s)?\b") for o in others if plain(o) and plain(o).split()[-1] != words[-1]]
    out, theirs = "", False
    for raw in BREAK.split(story):
        line = plain(raw)
        if not line:
            continue
        spot = who.search(line)
        start = spot.end() if spot else 0 if theirs and SAME.match(line) else None
        theirs = start is not None and not any(o.search(line) for o in rest)
        if start is None:
            continue
        for m in pattern.finditer(line, start):
            between = line[start:m.start()]
            near = " ".join(between.split()[-7:])
            if YOU.search(between) or LEFT.search(between) or any(o.search(between) for o in rest):
                break  # from here on it is about somebody else, or the weapon is gone
            if re.search(r"\b(?:his|her|their|its)(?: \w+){0,3}$", near) or re.search(rf"\b{HOLDS}\b", near) or not between.strip() or between.strip() == "s":
                out = names[m[1]]
    return out


def arm(world, plan: dict, story: str) -> dict:
    """Notes in the plan what each enemy fights with, as the story tells it. A retry then plays the same."""
    module = engine(world)
    foes = [*plan.get("foes", []), *world.fight.get("foes", [])]
    names = [f["name"] for f in foes] + [p.name for p in world.characters.values() if p.here]
    arms = {}
    for f in foes:
        person = world.characters.get(f["id"]) or world.characters.get(f.get("person", ""))
        if person and module.armed(world, person):
            continue
        found = seen(module, f["name"], story, names)
        if not found and person:
            found = next((r for i in person.inventory.values() if (r := carried(module, i.name))), "") or carried(module, person.about)
        if found:
            arms[f["id"]] = found
    return {**plan, "arms": arms} if arms else plan


def hand_out(world, plan: dict) -> None:
    """Gives them those weapons, before the round is played."""
    for f in [*plan.get("foes", []), *world.fight.get("foes", [])]:
        if ref := plan.get("arms", {}).get(f["id"]):
            person = world.characters.get(f["id"]) or world.characters.get(f.get("person", ""))
            if person:
                engine(world).give(world, person).dice["wields"] = ref
            elif f.get("stats"):
                f["stats"].setdefault("dice", {})["wields"] = ref
