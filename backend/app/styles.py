"""How the interface looks: the styles that come with the app, and the check of the player's own.

A style is a few colours, three fonts and some shapes; frontend/src/derive.ts works out every other colour.
The interface puts each value into a CSS variable of its own, so nothing here may hold anything but what `check` lets through.
"""
import json
import re
from pathlib import Path

READY = json.loads((Path(__file__).parent / "styles.json").read_text("utf-8"))
FONTS = ("Book", "Clean", "Typewriter", "Alegreya", "Andika", "Bangers", "Chakra Petch", "Cinzel", "Comic Neue", "Courier Prime", "EB Garamond", "Exo 2", "Grenze Gotisch", "Lora", "Patrick Hand", "Playfair Display", "Share Tech Mono", "Special Elite", "VT323")
CHOICES = {
    "shape": {"round": "Round", "cut": "Cut off"},
    "frame": {"single": "Single line", "double": "Double line", "shadow": "Hard shadow"},
    "pattern": {"none": "None", "leaves": "Leaves", "grid": "Grid", "dots": "Dots", "ruled": "Ruled paper", "meander": "Meander along the top", "petals": "Petals", "code": "Falling code", "paper": "Old paper"},
}
NUMBERS = {"corners": (0, 24), "border": (1, 2)}
COLOURS = {"bg": "Background", "text": "Text", "accent": "Buttons and marks", "player": "Your words", "panel": "Boxes"}
MOST = 200  # own styles


def check(style: dict) -> dict:
    """The style with nothing in it but known fields that hold what they should. The words of an error are for the player."""
    name = style.get("name")
    if not isinstance(name, str) or not (name := " ".join(name.split())) or len(name) > 40:
        raise ValueError("A style needs a name of at most 40 letters.")
    out = {"name": name}
    for key, label in COLOURS.items():
        value = style.get(key)
        if key == "panel" and value is None:
            continue  # worked out from the others
        if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError(f"{label}: this isn't a color the app knows.")
        out[key] = value.lower()
    for key, label in (("heading", "headings"), ("story", "the story"), ("ui", "buttons")):
        if style.get(key) not in FONTS:
            raise ValueError(f"The font for {label} isn't one that comes with the app.")
        out[key] = style[key]
    for key, choices in CHOICES.items():
        if not isinstance(style.get(key), str) or style[key] not in choices:
            raise ValueError(f"The style has a {key} the app doesn't know.")
        out[key] = style[key]
    for key, (low, high) in NUMBERS.items():
        value = style.get(key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"The style's {key} must be a whole number from {low} to {high}.")
        out[key] = value
    return out


def describe() -> dict:
    return {"ready": READY, "fonts": FONTS, "choices": {k: list(v.items()) for k, v in CHOICES.items()}}
