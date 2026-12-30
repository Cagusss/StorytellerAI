"""Taking back one recorded change, such as an item the narrator never really gave you.

Every line of a turn's history keeps the exact edits behind it: [path, before, after]. MISSING stands for
"wasn't there". Reversing checks that nothing has been built on the change since.
"""
import copy

from .rules import RULE_SETS

MISSING = {"missing": True}
# Follow from other things, or are filled in by the card writer.
FOLLOWS = {"health", "hue", "voice", "card", "seen", "past", "looks", "looks_gone", "usual_clothes", "clothes_apart", "split_from", "seed", "race", "sex", "about", "dealings", "developed", "faction", "edited", "here", "location", "own", "earlier"}


class CantUndo(Exception):
    pass


def edits(before: dict, after: dict, path: tuple = ()) -> list[list]:
    out = []
    for key in before.keys() | after.keys():
        a, b = before.get(key, MISSING), after.get(key, MISSING)
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict) and MISSING not in (a, b):
            out += edits(a, b, (*path, key))
        else:
            out.append([[*path, key], a, b])
    return out


def belongs(path: list[str], character: str, location: str, part: str = "") -> bool:
    """Whether an edit is part of this line. Edits made between two lines must not stick to the wrong one."""
    top, last = path[0], path[-1]
    if part == "looks" and last in ("looks", "looks_gone"):  # told by the story, unlike looks that the card writer filled in
        return path == [top, last] if character == "player" else path == ["characters", character, last]
    if top == "location":
        return len(path) == 1 and bool(location)
    if top == "locations":
        return path[1] == location and (len(path) == 2 or last not in FOLLOWS)
    if top == "characters":
        if character == "player":  # an item that changed hands, or those left behind on the way
            return "inventory" in path or (last == "here" and bool(location))
        return path[1] == character and (len(path) == 2 or (last not in FOLLOWS and last not in RULE_SETS))
    if top == "player":
        return character == "player" and last == "wears"
    if top == "quests":
        return character == "player" or last == "people"
    if top in ("inventory", "money", "sheet", "milestones", "life"):
        return character == "player"
    return top in ("factions", "found", "happened", "facts") and not character and not location


def reverse(state: dict, change: dict) -> list[list]:
    """Undo the edits of `change` in `state`, in place. Returns edits that bring it back."""
    done = []
    for path, before, after in reversed(change["edits"]):
        *way, key = path
        holder = state
        for step in way:
            holder = holder.get(step) if isinstance(holder, dict) else None
        if holder is None:
            raise CantUndo("What it belongs to is no longer there.")
        now = holder.get(key, MISSING)
        if now == before:
            continue
        done.append([path, now, before])
        if key == "level" and now != after:
            raise CantUndo("Another level has been gained since. Undo that first.")
        if after == MISSING:
            if now != MISSING:
                raise CantUndo("It is back already in another way.")
            holder[key] = before
        elif before == MISSING:
            if now == MISSING:
                continue
            if path[0] == "characters" and len(path) == 2:
                if now.get("edited"):
                    raise CantUndo("You have changed this card yourself. Remove it on the card instead.")
            elif path[0] != "locations" and now != after:
                raise CantUndo("It has changed since.")
            del holder[key]
        elif isinstance(before, list) and isinstance(after, list) and isinstance(now, list):
            holder[key] = before if now == after else [x for x in now if x in before or x not in after] + [x for x in before if x not in after and x not in now]
        elif _number(before) and _number(after) and _number(now):
            value = now + before - after
            if value < 0 and before >= 0:
                raise CantUndo("Part of it has been used up since.")
            holder[key] = value
        elif now != after:
            if key == "here":
                done.pop()
                continue
            raise CantUndo("It has changed since.")
        else:
            holder[key] = before
    return done[::-1]


def carry(changes: list, state: dict) -> tuple[list, dict]:
    """What the player did after a turn, done again after another telling of the same turn."""
    lines = []
    for c in changes:
        if isinstance(c, dict) and c.get("own") and not c.get("undone") and c.get("edits"):
            tried = copy.deepcopy(state)
            try:
                back = reverse(tried, {"edits": [[path, after, before] for path, before, after in c["edits"]]})
            except CantUndo:
                continue
            state = tried
            lines.append({**c, "edits": back})
    return lines, state


def _number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def toggle(changes: list, index: int, later: list, state: dict) -> tuple[list, dict]:
    """Undo or restore changes[index]. `later` holds everything recorded after its turn."""
    chosen = changes[index] if 0 <= index < len(changes) else None
    if not isinstance(chosen, dict) or not chosen.get("edits"):
        raise CantUndo("This one can't be undone by itself.")
    if any(path[0] in ("characters", "locations") and len(path) == 2 for path, _, _ in chosen["edits"]) and not chosen.get("undone"):
        ids = {path[1] for path, _, _ in chosen["edits"] if len(path) > 1}
        used = next((c for c in [*changes[index + 1:], *later] if isinstance(c, dict) and not c.get("undone") and not c.get("event")
                     and ids & {c.get("character"), c.get("location")}), None)
        if used:
            raise CantUndo(f"Something later builds on it: “{used['text']}”. Undo that first.")
    back = reverse(state, chosen)
    flipped = {**{k: v for k, v in chosen.items() if k != "undone"}, "edits": back, **({} if chosen.get("undone") else {"undone": True})}
    return [*changes[:index], flipped, *changes[index + 1:]], state
