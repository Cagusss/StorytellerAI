"""What an attack did and why, in plain words. All rules with a table use it, and the narrator tells it."""


def missed(roll: dict, at, ranged: bool, saved_by=(), plain: int = 10) -> str:
    """Why an attack failed. `saved_by`: (how much harder it made it, words), what was in the way last comes first. `plain`: what hits somebody who does nothing."""
    total, target = roll["total"], roll["target"]
    wide = f": the {'shot' if ranged else 'blow'} goes wide"
    if total >= target:  # something else stopped it, and that is told already
        return ""
    if total < plain or roll.get("natural") == 1:
        return wide
    edge = target
    for much, words in saved_by:
        edge -= max(0, much)
        if much > 0 and total >= edge:
            return f": {words}"
    return f": {at.name} gets out of the way" if saved_by or at.is_hero else f": {at.name} fends it off"


def dodged(at, quick: int, roll: dict, ranged: bool) -> str:
    """For somebody whose defence is one number: it goes wide, they are too quick, or they hold it off."""
    if roll["total"] >= roll["target"]:
        return ""
    if roll["total"] < 10 or roll.get("natural") == 1:
        return f": the {'shot' if ranged else 'blow'} goes wide"
    return f": {at.name} gets out of the way" if roll["total"] < 10 + max(0, quick) else f": {at.name} {'ducks away in time' if ranged else 'fends it off'}"


def weight(table, more: dict) -> dict:
    """How much of somebody a blow took and what is left of them, for the words below."""
    at = table.body(more.get("target") or "") if more.get("damage") else None
    if at is None or at.max_hp <= 3:  # wound levels are words already
        return {}
    return {"share": round(more["damage"] / at.max_hp, 2), "left": round(max(0, at.hp) / at.max_hp, 2), "who_hit": at.name}


def how_bad(share: float) -> str:
    return "a light wound" if share <= 0.15 else "a real wound" if share <= 0.4 else "a grave wound" if share <= 0.75 else "a terrible wound"


def state(left: float) -> str:
    return "down" if left <= 0 else "unhurt" if left >= 1 else "hurt but steady" if left > 0.5 else "badly hurt" if left > 0.2 else "barely standing"


def called(name: str) -> str:
    """ "an axe", "a blaster pistol" """
    return f"{'an' if name[:1].lower() in 'aeiou' else 'a'} {name.lower()}"
