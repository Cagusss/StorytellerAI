"""How pictures and videos look: words that go with every prompt. The list belongs to the player, who can add, change and delete."""
import json
import re
from pathlib import Path

BASIC = "none"  # no words at all, so the picture model draws as it does by itself
WORLD = "world"  # the art style the world names, if it does
READY = json.loads((Path(__file__).parent / "picture-styles.json").read_text(encoding="utf-8"))


def check(value) -> list[dict]:
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError("Too many styles.")
    out: list[dict] = []
    for item in value:
        if not isinstance(item, dict) or not all(isinstance(item.get(k, ""), str) for k in ("id", "label", "picture", "video")):
            raise ValueError("A style needs a name and words for pictures.")
        id_ = item.get("id", "")
        label, picture, video = (" ".join(item.get(k, "").split()) for k in ("label", "picture", "video"))
        if not re.fullmatch(r"[a-z0-9-]{1,40}", id_) or id_ in (BASIC, WORLD) or any(id_ == o["id"] for o in out):
            raise ValueError("A style can't be saved twice.")
        if not label or len(label) > 60:
            raise ValueError("A style needs a name of at most 60 letters.")
        if not picture or max(len(picture), len(video)) > 1000:
            raise ValueError(f"The style “{label}” needs words for pictures, at most 1000 letters.")
        if any(label.casefold() == o["label"].casefold() for o in out):
            raise ValueError(f"There is already a style called “{label}”.")
        out.append({"id": id_, "label": label, "picture": picture, "video": video})
    return out


def chosen(values, id_: str | None = None, of_world: str = "") -> dict:
    """The style that counts, with its words. One that has been deleted, or a world without a style of its own, means Basic."""
    id_ = id_ or values["images.style"]
    if id_ == WORLD and of_world:
        return {"id": WORLD, "label": "The world's own style", "picture": of_world, "video": of_world}
    mine = values["images.styles"]
    found = next((s for s in (READY if mine is None else mine) if s["id"] == id_), None)
    return {"id": id_, "label": found["label"], "picture": found["picture"], "video": found["video"] or found["picture"]} if found else {"id": BASIC, "label": "Basic", "picture": "", "video": ""}
