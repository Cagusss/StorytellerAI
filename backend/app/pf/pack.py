"""The Pathfinder rules pack, read when first needed. Made by tools/make_pf2e_pack.py; own.json is written by hand."""
import json
from functools import cached_property, lru_cache
from pathlib import Path

FOLDER = Path(__file__).parent.parent / "packs" / "pf2e"
KINDS = {"feat": "feats", "feature": "features", "action": "actions", "spell": "spells", "item": "items", "condition": "conditions", "heritage": "heritages", "class": "classes", "ancestry": "ancestries"}


class Pack:
    def __getattr__(self, name: str) -> dict:
        path = FOLDER / f"{name}.json"
        if name.startswith("_") or not path.exists():
            raise AttributeError(name)
        found = json.loads(path.read_text(encoding="utf-8"))
        for key, node in (self.own.get(name, {}) if name != "own" else {}).items():  # corrections and additions
            found[key] = {**found.get(key, {}), **node}
        self.__dict__[name] = found
        return found

    def get(self, link: str) -> dict | None:
        """The record behind an id such as "feat:toughness"."""
        kind, _, id_ = str(link).partition(":")
        return getattr(self, KINDS[kind]).get(id_) if kind in KINDS else None

    @cached_property
    def tagged(self) -> dict[str, list[str]]:
        """Ids of features and feats by tag, such as "barbarian-instinct"."""
        out: dict[str, list[str]] = {}
        for kind in ("feature", "feat"):
            for id_, node in getattr(self, KINDS[kind]).items():
                for tag in node.get("tags", []):
                    out.setdefault(tag, []).append(f"{kind}:{id_}")
        return out

    @cached_property
    def item_names(self) -> dict[str, str]:
        return {i["name"].casefold(): k for k, i in self.items.items()}

    @cached_property
    def monster_names(self) -> dict[str, str]:
        return {m["name"].casefold(): k for k, m in self.monsters.items()}

    def find_monster(self, *names: str) -> str:
        """The closest creature by name. "Old wolf" is a wolf; "goblin" is the weakest goblin."""
        for name in names:
            low = " ".join(name.casefold().split())
            if not low:
                continue
            if low in self.monster_names:
                return self.monster_names[low]
            words = [w.strip(",.") for w in low.split()]
            last = words[-1]
            ones = [last, *([last[:-3] + "f", last[:-3] + "fe"] if last.endswith("ves") else []), *([last[:-3] + "y"] if last.endswith("ies") else []), *([last[:-2]] if last.endswith("es") else []), *([last[:-1]] if last.endswith("s") else [])]
            words[-1] = next((w for w in ones if w in self.aliases or w in self.monster_names), last)
            low = " ".join(words)
            if swapped := self.aliases.get(low) or self.aliases.get(words[-1]):
                return swapped
            if words[-1] in self.monster_names:
                return self.monster_names[words[-1]]
            if known := next((k for w in reversed(words[:-1]) if (k := self.aliases.get(w) or self.monster_names.get(w))), ""):  # "bandit leader"
                return known
            close = [k for n, k in self.monster_names.items() if words[-1] in n.replace(",", " ").split()]
            if close and len(words[-1]) > 2:
                return min(close, key=lambda k: (abs(self.monsters[k]["level"] - 1), len(k), k))
        return ""

    @property
    def info(self) -> dict:
        return self.own["info"]

    @cached_property
    def aliases(self) -> dict[str, str]:
        return self.own.get("aliases", {})


@lru_cache(maxsize=1)
def load() -> Pack:
    return Pack()
