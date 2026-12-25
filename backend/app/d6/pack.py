"""The OpenD6 rules pack, read when first needed. Made by tools/make_opend6_pack.py; own.json is written by hand."""
import json
import re
from functools import cached_property, lru_cache
from pathlib import Path

FOLDER = Path(__file__).parent.parent / "packs" / "opend6"


def bare(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", name.casefold()).split())


class Pack:
    def __init__(self):
        read = lambda name: json.loads((FOLDER / f"{name}.json").read_text(encoding="utf-8"))  # noqa: E731
        self.own = read("own")
        self.attributes, self.skills = read("skills").values()
        self.items = read("items") | self.own["items"]
        self.careers = read("careers") | self.own["careers"]
        self.species, self.powers, self.options = read("species"), read("powers"), read("options")

    @property
    def info(self) -> dict:
        return self.own["info"]

    @cached_property
    def item_names(self) -> dict[str, str]:
        return {bare(i["name"]): k for k, i in self.items.items()} | {bare(n): k for n, k in self.own["also_called"].items()}

    def find_item(self, name: str) -> str:
        """The piece of equipment a name stands for. "Old blaster pistol" is a blaster pistol."""
        words = bare(name).split()
        for start in range(len(words)):
            tail = " ".join(words[start:])
            for w in (tail, tail[:-1] if tail.endswith("s") else tail):
                if w in self.item_names:
                    return self.item_names[w]
        return ""


@lru_cache(maxsize=1)
def load() -> Pack:
    return Pack()
