"""World files: what a world is made of, and the checks before one is imported or a card is saved.

`world.schema.json` is the exact definition of the format. Everything here works from it, so a new field in
the schema needs no code.
"""
import copy
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

FORMAT, VERSION = "storyteller-world", 1
SCHEMA = json.loads((Path(__file__).parent / "world.schema.json").read_text(encoding="utf-8"))
TYPES = tuple(SCHEMA["$defs"])
HEAD, START = SCHEMA["properties"]["world"], SCHEMA["properties"]["starts"]["items"]
REF = re.compile(rf"(?:{'|'.join(TYPES)})\.[a-z0-9-]+")
KINDS = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "number": (int, float)}
SAID = {"object": "a group of fields", "array": "a list", "string": "text", "integer": "a whole number", "boolean": "true or false", "number": "a number"}


def faults(value, schema: dict, path: str = "") -> list[str]:
    """What is wrong with `value`, in words. Knows the part of JSON Schema that the format uses."""
    at = path or "it"
    if "const" in schema:
        return [] if value == schema["const"] else [f"{at} must be {schema['const']}"]
    kind = schema.get("type")
    if kind and (not isinstance(value, KINDS[kind]) or (isinstance(value, bool) and kind != "boolean")):
        return [f"{at} must be {SAID[kind]}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{at} is “{value}”, but only these are allowed: {', '.join(map(str, schema['enum']))}"]
    if kind == "string":
        if len(value.strip()) < schema.get("minLength", 0):
            return [f"{at} is empty"]
        if len(value) > schema.get("maxLength", len(value)):
            return [f"{at} is {len(value)} characters long, at most {schema['maxLength']} are allowed"]
        if "pattern" in schema and not re.search(schema["pattern"], value):
            return [f"{at} is “{value[:60]}”, which doesn't have the right form"]
    if kind == "integer":
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            return [f"{at} is {value}, which is out of range"]
    out = []
    if kind == "array":
        for i, item in enumerate(value):
            out += faults(item, schema.get("items", {}), f"{path} {i + 1}".strip())
    if kind == "object":
        known, more = schema.get("properties", {}), schema.get("additionalProperties", True)
        out += [f"{f'{path}.{name}' if path else name} is missing" for name in schema.get("required", []) if name not in value]
        for name, item in value.items():
            inner = f"{path}.{name}" if path else name
            if name in known:
                out += faults(item, known[name], inner)
            elif more is False:
                out.append(f"{inner} isn't a field of this format")
            elif isinstance(more, dict):
                out += faults(item, more, inner)
    return out


def card_faults(card) -> list[str]:
    if not isinstance(card, dict) or card.get("type") not in TYPES:
        return ["the card has no known type"]
    return faults(card, SCHEMA["$defs"][card["type"]])


def refs(value) -> list[str]:
    """Ids of other cards anywhere inside. The free fields can't hold any."""
    if isinstance(value, str):
        return [value] if REF.fullmatch(value) else []
    if isinstance(value, dict):
        return [r for k, v in value.items() if k not in ("id", "extra", "rules", "tags", "aliases") for r in refs(v)]
    return [r for v in value for r in refs(v)] if isinstance(value, list) else []


def swap_refs(value, swap: dict[str, str]):
    """Point references elsewhere; to "" removes them together with the entry they are the point of."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in ("id", "extra", "rules", "tags", "aliases"):
                out[k] = v
            elif isinstance(v, str) and v in swap and k != "name":
                if swap[v]:
                    out[k] = swap[v]
                elif k == "to":
                    return None
            else:
                new = swap_refs(v, swap)
                if new is not None:
                    out[k] = new
        return out
    if isinstance(value, list):
        new = [swap.get(v, v) if isinstance(v, str) else swap_refs(v, swap) for v in value]
        return [v for i, v in enumerate(new) if v not in (None, "") and v not in new[:i]] if new != value else value
    return value


def slug(type_: str, name: str, taken) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()).strip("-")[:50] or "card"
    n, id_ = 1, f"{type_}.{base}"
    while id_ in taken:
        n += 1
        id_ = f"{type_}.{base}-{n}"
    return id_


def bare(name: str) -> str:
    return re.sub(r"^(the|a|an) ", "", " ".join(re.findall(r"\w+", name.casefold())))


def tidy(card: dict) -> dict:
    """Without empty fields: the format leaves out what isn't known."""
    def clean(v):
        if isinstance(v, dict):
            return {k: c for k, x in v.items() if (c := clean(x)) not in ("", None, [], {})}
        if isinstance(v, list):
            return [c for x in v if (c := clean(x)) not in ("", None, [], {})]
        return v.strip() if isinstance(v, str) else v
    out = clean(card)
    if card.get("type") in TYPES:
        out.setdefault("data", {})
    return out


def check(head: dict, cards: list, starts: list) -> tuple[list[dict], list[dict]]:
    """(problems, warnings), each {card, text}. With problems a world isn't imported."""
    problems = [{"card": "world", "text": f} for f in faults(head, HEAD)]
    warnings, seen, names = [], {}, {}
    for i, card in enumerate(cards):
        label = card.get("id") if isinstance(card, dict) and isinstance(card.get("id"), str) else f"card {i + 1}"
        wrong = card_faults(card)
        problems += [{"card": label, "text": f} for f in wrong]
        if label in seen:
            problems.append({"card": label, "text": "the same id is used twice"})
        if isinstance(card, dict):
            seen[label] = card
        if not wrong:
            for name in {bare(n) for n in (card["name"], *card.get("aliases", []))} - {""}:
                names.setdefault((card["type"], name), []).append(label)
    for label, card in seen.items():
        problems += [{"card": label, "text": f"refers to {r}, which doesn't exist"} for r in dict.fromkeys(refs(card)) if r not in seen]
        if card.get("type") == "location":
            way, at = [label], parent(card)
            while at in seen and at not in way:
                way.append(at)
                at = parent(seen[at])
            if at == label:
                problems.append({"card": label, "text": "is inside itself: " + " in ".join([*way, at])})
    for i, start in enumerate(starts):
        label = f"opening “{start['name']}”" if isinstance(start, dict) and isinstance(start.get("name"), str) else f"opening {i + 1}"
        problems += [{"card": label, "text": f} for f in faults(start, START)]
        problems += [{"card": label, "text": f"refers to {r}, which doesn't exist"} for r in dict.fromkeys(refs(start)) if r not in seen]
    for (_, name), ids in names.items():
        if len(set(ids)) > 1:
            warnings.append({"card": ids[0], "text": f"shares the name “{name}” with {', '.join(dict.fromkeys(ids[1:]))}"})
    return problems, warnings


def parent(card: dict) -> str:
    data = card.get("data")
    at = data.get("parent") if isinstance(data, dict) else ""
    return at if isinstance(at, str) else ""


def join(files: list) -> tuple[dict, list, list, list[dict]]:
    """One world out of one or more files: (head, cards, starts, problems)."""
    problems, parts = [], []
    for n, data in enumerate(files, 1):
        label = f"file {n}" if len(files) > 1 else "file"
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            problems.append({"card": label, "text": "isn't a world file"})
            continue
        if isinstance(data.get("format_version"), int) and data["format_version"] > VERSION:
            problems.append({"card": label, "text": "was made for a newer version of this app"})
            continue
        shape = {**SCHEMA, "properties": {**SCHEMA["properties"], "cards": {"type": "array"}, "starts": {"type": "array"}, "world": {"type": "object"}}}
        wrong = faults(data, shape)
        problems += [{"card": label, "text": f} for f in wrong]
        if not wrong:
            parts.append(data)
    if problems or not parts:
        return {}, [], [], problems or [{"card": "file", "text": "there is nothing in it"}]
    parts.sort(key=lambda p: p.get("part", {}).get("number", 1))
    if len({str(p["world"].get("id")) for p in parts}) > 1:
        problems.append({"card": "file", "text": "these files belong to different worlds. Import them one by one"})
    of = parts[0].get("part", {}).get("of", 1)
    numbers = [p.get("part", {}).get("number", 1) for p in parts]
    if len(numbers) != len(set(numbers)):
        problems.append({"card": "file", "text": "the same part is there twice"})
    if missing := sorted(set(range(1, of + 1)) - set(numbers)):
        problems.append({"card": "file", "text": f"part {', '.join(map(str, missing))} of {of} is missing. Pick all parts at once"})
    return parts[0]["world"], [c for p in parts for c in p["cards"]], [s for p in parts for s in p.get("starts", [])], problems


def differences(old: dict, new: dict) -> list[dict]:
    """The fields in which two versions of a card differ, for the player to compare."""
    def full(value):
        """Without empty fields: leaving one out means the same."""
        if isinstance(value, dict):
            return {k: x for k, v in value.items() if (x := full(v)) not in ("", None, [], {})}
        return [full(v) for v in value] if isinstance(value, list) else value

    a, b = ({**full({k: v for k, v in c.items() if k not in ("data", "origin", "locked")}), **full(c.get("data") or {})} for c in (old, new))
    return [{"field": k, "old": a.get(k), "new": b.get(k)} for k in dict.fromkeys([*a, *b]) if a.get(k) != b.get(k)]


# Fields a new card is as good without, or that only the author can know.
LEFT_OPEN = {"attitude_to_player", "standing", "order", "day", "status", "deadline", "follow_up", "value", "exits", "adult_age", "alive"}


@lru_cache(maxsize=None)
def for_model(type_: str) -> str:
    """The definition of a card without what a model shouldn't write, as JSON text."""
    schema = copy.deepcopy(SCHEMA["$defs"][type_])
    for name in ("locked", "origin", "extra", "use"):
        schema["properties"].pop(name, None)
    data = schema["properties"]["data"]["properties"]
    for name in ("rules", "map"):
        data.pop(name, None)
    # A small model leaves out whatever it may, so the fields that make a card useful are demanded.
    schema["properties"]["data"]["required"] = [n for n, f in data.items() if n not in LEFT_OPEN and f.get("type") in ("string", "array", "integer")]
    schema["required"] = [*dict.fromkeys([*schema["required"], *(n for n in ("description", "looks", "usual_clothes") if n in schema["properties"])])]
    # Ollama's grammar can't hold a length limit together with free text, and the app checks it anyway.
    schema["properties"]["summary"].pop("maxLength", None)
    return json.dumps(schema)
