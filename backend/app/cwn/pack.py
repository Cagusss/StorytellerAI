"""The Cities Without Number rules pack, read when first needed. Made by tools/make_cwn_pack.py; own.json is written by hand."""
import json
import re
from functools import cached_property, lru_cache
from pathlib import Path

FOLDER = Path(__file__).parent.parent / "packs" / "cwn"


def bare(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", name.casefold()).split())


class Pack:
    def __init__(self):
        read = lambda name: json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))  # noqa: E731
        self.own, self.items, self.skills = read("own"), read("items"), read("skills")
        self.edges, self.foci, self.backgrounds, self.npcs = read("edges"), read("foci"), read("backgrounds"), read("npcs")
        custom = {"name": "Own kind", "text": "None of the ready ones. You choose the background, the Edges and everything else yourself.", "attributes": {"str": 11, "dex": 14, "con": 12, "int": 10, "wis": 9, "cha": 7},
                  "background": "criminal", "skills": ["shoot", "notice", "sneak", "exert", "talk"], "edges": ["hard-to-kill", "veterans-luck"], "focus": "alert", "focus_skill": "", "item": "heavy-pistol"}
        self.types = read("types") | {"custom": custom}

    @property
    def info(self) -> dict:
        return self.own["info"]

    @cached_property
    def item_names(self) -> dict[str, str]:
        return {bare(i["name"]): k for k, i in self.items.items() if i["kind"] not in ("Verb", "Subject")} | {bare(n): k for n, k in self.own["also_called"].items()}

    def find_item(self, name: str) -> str:
        """The piece of equipment a name stands for. "Old heavy pistol" is a heavy pistol."""
        words = bare(name).split()
        for start in range(len(words)):
            tail = " ".join(words[start:])
            for w in (tail, tail[:-1] if tail.endswith("s") else tail):
                if w in self.item_names:
                    return self.item_names[w]
        return ""

    def find_program(self, name: str, ref: str = "") -> str:
        """The Verb or Subject something carried is, such as "Program: Unlock"."""
        id_ = ref or bare(name).removeprefix("program ").replace(" ", "-")
        return id_ if self.items.get(id_, {}).get("kind") in ("Verb", "Subject") else ""


@lru_cache(maxsize=1)
def load() -> Pack:
    return Pack()
