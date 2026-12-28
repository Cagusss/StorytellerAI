"""The world a story is played in, as cards that several stories share.

The world keeps lasting facts, a story what happened in it. People and places enter a story's state when the
story reaches them, with the id of their card. What the story hasn't changed keeps following the card.
"""
import json
import math
import re
import zlib
from types import SimpleNamespace

from . import worldfile
from .party import Terms
from .rules import NpcStats
from .world import Faction, Item, Person, Place, Quest, Situation, World, _find, new_id, plain, tied_to
from .restrictions import age_guessed
from .worldfile import bare, slug

GROUPS = {"characters": "character", "locations": "location", "factions": "faction", "quests": "quest", "found": ""}
CARD_CAP = 450  # tokens
ALWAYS_CAP = 260
NOT_NAMES = {"the", "a", "an", "old", "young", "big", "little", "captain", "mayor", "brother", "sister", "mother", "father", "lord", "lady", "king", "queen", "prince", "princess", "doctor", "dr", "sir",
             "master", "darth", "general", "admiral", "colonel", "commander", "lieutenant", "sergeant", "major", "foreman", "governor", "senator", "judge", "agent", "grand", "chief", "uncle", "aunt"}
# Names that are also everyday words. In "I saw the way" nobody is named, so these count only with a capital letter.
ORDINARY = {"saw", "way", "works", "path", "core", "basic", "pot", "pocket", "force", "elder", "keeper", "wick", "wheel", "guild", "navy", "capital", "unbound", "visions", "scholar", "mystic", "knight",
            "lantern", "grub", "chorus", "cipher", "silt", "sorrel", "sparrow", "sable", "marshal", "madame", "rook", "binary", "supreme", "spice", "warden", "dusty", "duchess", "will", "grace", "hope", "rose",
            "mark", "may", "art", "bill", "jack", "rich", "faith", "hunter", "smith", "baker", "cook", "miller", "stone", "wood", "hill", "ash", "dawn", "storm", "shadow", "count", "bishop", "page"}
# Kinds of places every world has many of: "the forest" is the one nearby, not a famous one far away.
PLACES = {"forest", "wood", "woods", "temple", "village", "town", "city", "cave", "caves", "market", "square", "tavern", "inn", "bar", "cantina", "docks", "harbour", "station", "palace", "castle", "tower",
          "bridge", "desert", "mountain", "mountains", "river", "lake", "camp", "ruins", "ship", "hangar", "prison", "farm", "mill", "church", "shrine", "library", "cellar", "road", "gate", "house", "mine", "mines"}
PLAN_CAP = 500
SETTING_CAP = 4000  # what the player wrote about the world is never cut to a summary
COMMON = {"always", "house", "road", "north", "south", "east", "west", "gate", "tower", "river", "forest", "market", "harbour", "station", "ship"}


def tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / 3.2)


def mark(value) -> int:
    return zlib.crc32(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())


def about(card: dict) -> str:
    """Summary and full text. Some worlds repeat the one in the other, some only add to it."""
    summary, text = card["summary"], card.get("description") or ""
    return text if text and text.startswith(summary.rstrip("….")[:60]) else f"{summary} {text}".strip()


class Atlas:
    def __init__(self, id_: str, head: dict, starts: list[dict], cards: dict[str, dict]):
        self.id, self.head, self.starts, self.cards = id_, head, starts, cards
        self.by_type: dict[str, dict[str, SimpleNamespace]] = {}
        self._words: dict[str, list[str]] = {}
        for key, card in cards.items():
            entry = SimpleNamespace(name=card["name"], aliases=card.get("aliases", []), role="")
            self.by_type.setdefault(card["type"], {})[key] = entry
            names = [bare(card["name"]), *map(bare, card.get("aliases", []))]
            if card["type"] == "character" and card["name"][:1].isupper() and len(card["name"].split()) > 1:
                names.append(first if (first := bare(card["name"].split()[0])) not in NOT_NAMES else "")
            self._words[key] = [n for n in dict.fromkeys(names) if len(n) > 2 and n not in COMMON]

    def __deepcopy__(self, _):  # shared and never changed; a new one is made when the world changes
        return self

    # --- looking things up ---

    def name(self, id_: str) -> str:
        return self.cards[id_]["name"] if id_ in self.cards else ""

    def data(self, id_: str) -> dict:
        return self.cards.get(id_, {}).get("data") or {}

    def around(self, id_: str) -> list[str]:
        """A place and the larger places it is in, nearest first."""
        out = []
        while id_ in self.cards and id_ not in out:
            out.append(id_)
            id_ = self.data(id_).get("parent", "")
        return out

    def find(self, type_: str, name: str, near: list[str] = ()) -> str | None:
        """By name or alias. People who live where the story is come first, so "the innkeeper" is the one here."""
        group = self.by_type.get(type_, {})
        if near and type_ == "character":
            local = {k: e for k, e in group.items() if self.data(k).get("home") in near}
            for place in near:
                if key := _find({k: e for k, e in local.items() if self.data(k)["home"] == place}, name):
                    return key
        found, wanted = _find(group, name), bare(name)
        if not found or wanted == bare(self.cards[found]["name"]):
            return found
        alias = next((a for a in self.cards[found].get("aliases", []) if bare(a) == wanted), "")
        if type_ == "character":
            # A short alias such as "the judge" means someone here, not one of many elsewhere.
            if not name[:1].isupper():
                return None
            # "Captain" or the name of a whole people isn't yet the one person whose name begins with it.
            if not alias and (wanted in NOT_NAMES or any(_find({k: e}, name) for t in ("race", "faction", "creature", "culture") for k, e in self.by_type.get(t, {}).items())):
                return None
        if type_ == "location" and not self._near(found, near) and (alias == alias.lower() if alias else wanted in PLACES):
            return None
        return found

    def _near(self, id_: str, near: list[str]) -> bool:
        """In the same part of the world? In a small world everything is."""
        if len(self.by_type.get("location", {})) < 40:
            return True
        return any(self.data(i).get("parent") for i in {*self.around(id_)} & {*near})

    def named_in(self, text: str, written: str | None = None) -> list[str]:
        """`text` is plain; `written` is how it was typed, to tell a name from an everyday word."""
        text = f" {text} "
        capital = {w.casefold() for w in re.findall(r"\w+", written) if w[:1].isupper()} if written is not None else None

        def named(id_: str, n: str) -> bool:
            return f" {n} " in text and (capital is None or n not in ORDINARY or n in capital or self.cards[id_]["type"] in ("creature", "item"))
        return [k for k, names in self._words.items() if any(named(k, n) for n in names)]

    def here(self, world: World) -> list[str]:
        place = world.place
        return self.around(place.world_card) if place and place.world_card in self.cards else self.around(self.find("location", place.inside) or "") if place and place.inside else []

    # --- from a card into a story ---

    def _secrets(self, card: dict) -> str:
        return " ".join(s["text"] + (f" (Comes out when: {s['reveal_when']})" if s.get("reveal_when") else "") for s in card.get("secrets", []))

    def ties(self, card: dict, to: set[str] | None = None) -> list[str]:
        """Its connections as "rival of: Marta Kell", those to `to` only when given."""
        return [f"{link['relation']}: {self.name(link['to'])}" for link in card.get("links", []) if link["to"] in self.cards and link["to"] != card["id"] and (to is None or link["to"] in to)]

    def fields(self, card: dict) -> dict:
        """What a story's record takes from its card and goes on following."""
        data = card.get("data") or {}
        names = lambda ids: [self.name(i) for i in ids if i in self.cards]  # noqa: E731
        from .matter import divided  # it needs the world itself
        told = about(card)
        if card["type"] == "character":
            manner = [data.get("personality", ""), f"Fears: {data['fears']}" if data.get("fears") else ""]
            terms = data.get("party") or {}
            return {"name": card["name"], "aliases": card.get("aliases", []), "role": data.get("role", ""), "about": told, "looks": card.get("looks", ""), "usual_clothes": card.get("usual_clothes", ""), "age": data.get("age"), "race": self.name(data.get("race") or ""),
                    "personality": " ".join(m for m in manner if m), "speech": data.get("voice", ""), "goals": data.get("goals", ""), "secrets": self._secrets(card), "faction": ", ".join(names(data.get("factions", []))), "ties": self.ties(card),
                    "threat": data.get("threat", ""), "terms": {k: terms[k] for k in ("can_join", "join_at", "objects_to", "leaves_over") if k in terms}}
        if card["type"] == "location":
            exits = [e["to"] for e in data.get("exits", []) if isinstance(e, dict) and e.get("to")] or [k for k in self.by_type["location"] if self.data(k).get("parent") == card["id"]]
            return {"name": card["name"], "description": told, "looks": card.get("looks", ""), "terrain": data.get("terrain", ""), "hazards": ", ".join(data.get("hazards", [])),
                    "things": ", ".join(data.get("services", [])), "connections": names(exits)[:8], "inside": self.name(data.get("parent", ""))}
        if card["type"] == "faction":
            return {"name": card["name"], "description": told}
        if card["type"] == "quest":
            return {"name": card["name"], "objective": "; ".join(data.get("objectives", [])) or card["summary"], "people": names([data["giver"]]) if data.get("giver") else [],
                    "giver": self.name(data.get("giver") or ""), "reward": data.get("reward") or "", **dict(zip(("matter", "truth"), divided(data.get("matter") or "", data.get("truth") or "")))}
        return {}

    @staticmethod
    def _take(record: dict, name: str, value) -> None:
        if name == "terms":
            record["party"] = {**Terms().model_dump(), **(record.get("party") or {}), **value}
        else:
            record[name] = value

    @staticmethod
    def _held(record: dict, name: str):
        if name == "terms":
            return {k: v for k, v in (record.get("party") or {}).items() if k != "known"}
        return record.get(name)

    def bring(self, world: World, id_: str) -> str:
        """The record of a card in this story, made if the story hasn't met it. Returns its key."""
        card = self.cards[id_]
        group = next(g for g, t in GROUPS.items() if t == card["type"])
        records = getattr(world, group)
        for key, record in records.items():
            if record.world_card == id_ or id_ in getattr(record, "merged", ()):
                return key
        values: dict = {"world_card": id_, "seed": {}}
        for name, value in self.fields(card).items():
            self._take(values, name, value)
            values["seed"][name] = mark(self._held({**Terms().model_dump(), **values}, name) if name != "terms" else {k: v for k, v in values["party"].items() if k != "known"})
        data = card.get("data") or {}
        if group == "characters":
            values |= {"alive": data.get("alive", True), "relationship": data.get("attitude_to_player", 0), "location": self.name(data.get("home", "")),
                       "inventory": {new_id(): Item(name=n) for n in data.get("belongings", [])}, "social": data.get("social")}
            person = records[id_] = Person(**values, clothes_apart="yes" if card.get("usual_clothes") else "")
            self.numbers(world, person)
        elif group == "locations":
            usual = data.get("usual_conditions") or {}
            records[id_] = Place(**values, **{k: usual[k] for k in ("weather", "temperature", "light") if usual.get(k)})
        elif group == "factions":
            records[id_] = Faction(**values, standing=data.get("standing", 0))
        else:
            records[id_] = Quest(**values, status="available")
        return id_

    def numbers(self, world: World, person: Person) -> None:
        """Game values written on their own card, or on that of the creature they are."""
        key = person.world_card or self.find("creature", person.name) or self.find("creature", re.sub(r"s$", "", person.name))
        card = self.cards.get(key or "", {})
        data = card.get("data") or {}
        if not person.threat and data.get("threat"):
            person.threat = "ordinary" if data["threat"] == "harmless" else data["threat"]
        if getattr(person.stats, world.rules_mode) is not None:
            return
        rules = (data.get("rules") or {}).get(world.rules_mode)
        if not isinstance(rules, dict) or not rules:
            return
        from .systems import ENGINES, engine
        if hasattr(ENGINES.get(world.rules_mode), "card_stats"):
            setattr(person.stats, world.rules_mode, ENGINES[world.rules_mode].card_stats(rules, person.threat))
            return
        base = NpcStats.for_threat(world.rules_mode, person.threat).model_dump()
        if rules.get("monster") and world.rules_mode in ENGINES:
            base |= {k: v for k, v in engine(world).stats_for(str(rules["monster"]), "", person.threat).model_dump().items() if v}
        own = {k: v for k, v in rules.items() if k in NpcStats.model_fields and k not in ("monster", "effects", "used", "temp_hp")}
        own.setdefault("max_hp", own.get("hp", base["max_hp"]))
        own.setdefault("hp", own["max_hp"])
        try:
            setattr(person.stats, world.rules_mode, NpcStats(**{**base, **own}))
        except ValueError:
            pass  # values that mean nothing under these rules: the usual ones for the threat are used

    @staticmethod
    def _split_before(record: dict, card: dict) -> tuple[str, ...]:
        """A story splits the clothes from looks where the world's card has both in one text. Returns the fields that stay as they are.
        Once the card says something else, the story takes that again."""
        looks, clothes = card.get("looks", ""), card.get("usual_clothes", "")
        seed = record["seed"]
        if seed.get("looks", mark(looks)) != mark(record.get("looks")):  # the story has its own look for them
            return ("looks", *(() if "usual_clothes" in seed else ("usual_clothes",)))
        if record.get("split_from"):
            if not clothes and mark(looks) == record["split_from"]:
                return "looks", "usual_clothes"
            record["split_from"], record["clothes_apart"] = 0, ""
        if clothes:
            record["clothes_apart"] = "yes"
        elif mark(looks) != mark(record.get("looks")):
            record["clothes_apart"] = ""
        return ()

    def follow(self, state: dict) -> dict:
        """Changes made to cards since reach the story's records, except where the story went its own way."""
        renamed: dict[str, dict[str, str]] = {}
        for group in GROUPS:
            for record in (state.get(group) or {}).values():
                card = self.cards.get(record.get("world_card") or "")
                if not card or not record.get("seed"):
                    continue
                kept = self._split_before(record, card) if group == "characters" else ()
                for name, value in self.fields(card).items():
                    if name in kept:
                        continue
                    now = mark(self._held(record, name))
                    if name in record["seed"] and record["seed"][name] != now:
                        continue
                    old = record.get(name)
                    if name == "terms":
                        value = {**{k: v for k, v in Terms().model_dump().items() if k != "known"}, **value}
                    if mark(value) != now:
                        self._take(record, name, value)
                        if name == "name":
                            renamed.setdefault(group, {})[old] = value
                    record["seed"][name] = mark(self._held(record, name))
        if places := renamed.get("locations"):
            state["location"] = places.get(state.get("location"), state.get("location", ""))
            for person in (state.get("characters") or {}).values():
                person["location"] = places.get(person.get("location"), person.get("location", ""))
            for place in (state.get("locations") or {}).values():
                place["connections"] = [places.get(n, n) for n in place.get("connections", [])]
                place["inside"] = places.get(place.get("inside"), place.get("inside", ""))
        if people := renamed.get("characters"):
            for quest in (state.get("quests") or {}).values():
                quest["people"] = [people.get(n, n) for n in quest.get("people", [])]
                quest["giver"] = people.get(quest.get("giver"), quest.get("giver", ""))
        return state

    def begin(self, world: World, start: dict) -> None:
        """Set the stage of one of the world's openings."""
        place = world.locations[self.bring(world, start["location"])]
        world.location, place.seen = place.name, world.now
        if start.get("time"):
            hours, minutes = map(int, start["time"].split(":"))
            world.minutes = min(1439, hours * 60 + minutes)
        world.day = start.get("day", 1)
        place.seen = world.now
        for id_ in start.get("present", []):
            if id_ in self.cards:
                person = world.characters[self.bring(world, id_)]
                person.here, person.location = True, place.name
        for id_ in start.get("quests", []):
            if id_ in self.cards:
                world.quests[self.bring(world, id_)].status = "active"
        if start.get("matter"):
            world.situations = [Situation(id=new_id(), matter=start["matter"].strip(), truth=(start.get("truth") or "").strip())]
        world.give_colours()

    # --- from a story into the world ---

    def grow(self, world: World, keys: set[str] | None = None, taken: set[str] = frozenset()) -> dict[str, dict]:
        """Cards for what the story found and has no card yet: key in the story -> card. The card is new, unless the
        world has one of exactly that name, perhaps found by another story."""
        out: dict[str, dict] = {}
        taken = {*self.cards, *taken}
        tied = {r.world_card for g in GROUPS for r in getattr(world, g).values()}
        spots = {bare(p.name): p.world_card for p in world.locations.values() if p.world_card in self.cards}
        for group in ("locations", "characters", "factions", "found"):
            for key, record in getattr(world, group).items():
                if record.world_card in self.cards or (keys is not None and key not in keys) or getattr(record, "card", "") == "pending":
                    continue
                type_ = GROUPS[group] or record.type
                same = next((k for k, e in self.by_type.get(type_, {}).items() if bare(e.name) == bare(record.name) and k not in tied), None)
                if same:
                    tied.add(same)
                    out[key] = self.cards[same]
                    if group == "locations":
                        spots[bare(record.name)] = same
                    continue
                id_ = slug(type_, record.name, taken)
                taken.add(id_)
                card = worldfile.tidy(self._card_of(type_, record, spots, world))
                card["id"] = id_
                if worldfile.card_faults(card):
                    taken.discard(id_)
                    continue
                out[key] = card
                if group == "locations":
                    spots[bare(record.name)] = id_
        return out

    def _spot(self, name: str, spots: dict[str, str]) -> str:
        return spots.get(bare(name)) or self.find("location", name) or ""

    def _card_of(self, type_: str, r, spots: dict[str, str], world: World) -> dict:
        text = getattr(r, "about", "") or getattr(r, "description", "") or getattr(r, "fact", "")
        card = {"type": type_, "id": "", "name": r.name[:200], "origin": "story", "description": text}
        if type_ == "character":
            card["summary"] = text or f"{r.name}, {r.role or 'someone met in a story'}. {r.personality}".strip()
            card |= {"aliases": r.aliases, "looks": r.looks, "usual_clothes": r.usual_clothes, "secrets": [{"text": r.secrets}] if r.secrets else []}
            faction = next((f.world_card for f in world.factions.values() if bare(f.name) == bare(r.faction) and f.world_card in self.cards), "") or (self.find("faction", r.faction) if r.faction else "")
            card["links"] = [{"to": id_, "relation": said} for t in r.ties if (said := t.rpartition(": ")[0].strip()) and (id_ := self.find("character", tied_to(t)))]
            card["data"] = {"age": age_guessed(r.age, f"{r.name} {r.role} {r.looks}"), "role": r.role or "acquaintance", "home": self._spot(r.location, spots) if r.location else "",
                            "personality": r.personality, **({"voice": r.speech} if r.speech else {}), "goals": r.goals, "threat": r.threat, "factions": [faction] if faction else [],
                            "party": {k: v for k, v in r.party.model_dump(exclude={"known"}).items() if v not in (None, [], "")}}
        elif type_ == "location":
            card["summary"] = text or f"{r.name}, a place found in a story."
            ways = [i for n in r.connections if (i := self._spot(n, spots))]
            card |= {"looks": r.looks, "data": {"kind": "other", "terrain": r.terrain, "parent": self._spot(r.inside, spots) if r.inside else "", "exits": [{"to": i} for i in dict.fromkeys(ways)]}}
        else:
            card["summary"] = text or f"{r.name}, first heard of in a story."
            card["data"] = {"rule": text or r.name} if type_ == "law" else {}
        summary = " ".join(card["summary"].split())
        card["summary"] = summary if len(summary) <= 300 else summary[:299].rsplit(" ", 1)[0] + "…"
        return card

    # --- what the models are told ---

    def heading(self, setting: bool = True) -> str:
        """The world as a whole, for every prompt. `setting` False leaves out the summary when `always` begins with it."""
        h = self.head
        begins = self.cards.get("lore.setting", {}).get("description", "").startswith(h["summary"].rstrip("…"))
        lines = [f"{h['name']}." + ("" if begins and not setting else f" {h['summary']}")]
        for label, key in (("Genre", "genre"), ("Themes", "themes")):
            if h.get(key):
                lines.append(f"{label}: {', '.join(h[key]) if isinstance(h[key], list) else h[key]}.")
        if when := h.get("calendar"):
            lines.append("Time in this world: " + ", ".join(str(x) for x in (when.get("year"), when.get("note")) if x) + ".")
        if h.get("narrator_rules"):
            lines.append("Rules of this world for the narrator:\n" + "\n".join(f"- {r}" for r in h["narrator_rules"]))
        if h.get("avoid"):
            lines.append(f"Must not appear: {', '.join(h['avoid'])}.")
        return "\n".join(lines)

    def always(self) -> str:
        return "\n".join(self.text(k, SETTING_CAP if k == "lore.setting" else ALWAYS_CAP) for k, c in self.cards.items() if c.get("use") == "always")

    def short(self, id_: str) -> str:
        c = self.cards[id_]
        return f"- {c['name']} ({c['type']}): {c['summary']}"

    def text(self, id_: str, cap: int = CARD_CAP) -> str:
        """A whole card as one line, most important first, as far as it fits."""
        c = self.cards[id_]
        line = f"- {c['name']} ({c['type']}): {about(c)}"
        if tokens(line) > cap:
            line = self.short(id_)
        for label, value in self._facts(c):
            extra = f" {label}: {value.rstrip('.')}."
            if value and tokens(line + extra) <= cap:
                line += extra
        return line

    def _say(self, value) -> str:
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, dict):
            return ", ".join(s if k in ("to", "name", "text", "item", "phrase") else f"{k.replace('_', ' ')} {s}" for k, v in value.items() if (s := self._say(v)))
        if isinstance(value, list):
            return "; ".join(s for v in value if (s := self._say(v)))
        value = str(value)
        return self.name(value) if worldfile.REF.fullmatch(value) else value

    def _facts(self, card: dict):
        data = card.get("data") or {}
        first = ("rule", "when", "then", "penalty", "can", "cannot", "objectives", "giver", "reward", "deadline")
        for key in [*(k for k in first if k in data), *(k for k in data if k not in first and k not in ("rules", "map", "kind", "party", "attitude_to_player", "alive", "standing", "order", "status", "once", "known_to_player", "matter", "truth"))]:
            yield key.replace("_", " ").capitalize(), self._say(data[key])
        for link in card.get("links", []):
            yield link["relation"].capitalize(), self.name(link["to"])
        for label, value in (card.get("extra") or {}).items():
            yield label, value
        if card.get("secrets") and card["type"] != "character":
            yield "SECRET, unknown to the player; never state it outright", self._secrets(card)

    def open_text(self, id_: str) -> str:
        """What a card says without its secrets."""
        return " ".join([self.name(id_), about(self.cards[id_]), *(value for label, value in self._facts(self.cards[id_]) if not label.startswith("SECRET"))])

    def _open(self, world: World) -> list[str]:
        """The world's own quests the player has been offered or has taken on."""
        return [q.world_card for q in world.quests.values() if q.status in ("available", "active") and q.world_card in self.cards]

    def _matter(self, world: World) -> set[str]:
        """People who are here or gave an open quest."""
        return {p.world_card for p in world.characters.values() if p.here and p.world_card in self.cards} | {g for q in self._open(world) if (g := self.data(q).get("giver")) in self.cards}

    def bound(self, world: World, id_: str) -> str:
        """How this person is connected to those who matter now, in both directions, or nothing when only a text says so."""
        near = self._matter(world) - {id_}
        said = [*self.ties(self.cards[id_], near), *(f"{self.name(k)}, {t}" for k in sorted(near) for t in self.ties(self.cards[k], {id_}))]
        return f" Connected: {'; '.join(said[:4])}." if said else ""

    def tied(self, world: World) -> list[str]:
        """People the world ties to those who are here or gave an open quest, such as a master, a sister or a rival."""
        key = self._matter(world)
        words = lambda id_: f" {bare(json.dumps([about(self.cards[id_]), self.cards[id_].get('secrets', []), self._say(self.data(id_))], ensure_ascii=False))} "  # noqa: E731
        linked = {link["to"] for k in key for link in self.cards[k].get("links", [])}
        told = {k: words(k) for k in [*key, *self._open(world)]}
        out, sure = [], []
        for id_, entry in self.by_type.get("character", {}).items():
            if id_ in key or not self.data(id_).get("alive", True):
                continue
            own = f" {bare(entry.name)} "
            if id_ in linked or any(link["to"] in key for link in self.cards[id_].get("links", [])):
                sure.append(id_)
            elif any(own in t for t in told.values()):
                out.append(id_)
            elif any(f" {bare(self.name(k))} " in words(id_) for k in key):
                out.append(id_)
        return [*sure, *out][:4]  # a connection the world states counts more than a name in a text

    def offered_by(self, world: World, name: str) -> dict | None:
        """A quest of the world this person gives and that hasn't come up in the story."""
        met = {q.world_card for q in world.quests.values()}
        giver = next((p.world_card for p in world.characters.values() if p.name == name), "")
        return next((self.cards[k] for k in self.by_type.get("quest", {}) if giver and self.data(k).get("giver") == giver and self.data(k).get("status") != "hidden" and k not in met), None)

    def truths(self, world: World) -> str:
        """What the world itself says about the open quests and the people in them, secrets too. For the plan only, never for the player."""
        explained = self._explained(world)
        lines = [self._beside_matter(k) if k in explained else self.text(k, PLAN_CAP) for k in self._open(world)[:3]]
        for id_ in dict.fromkeys([*(p.world_card for p in world.characters.values() if p.here and p.world_card in self.cards), *(g for q in self._open(world) if (g := self.data(q).get("giver")) in self.cards), *self.tied(world)]):
            card = self.cards[id_]
            secret = self._secrets(card)
            ties = "; ".join(self.ties(card)[:6])
            lines.append(self.short(id_) + (f" Connections: {ties}." if ties else "") + (f" Wants: {goal.rstrip('.')}." if (goal := self.data(id_).get("goals")) else "") + (f" Secret: {secret}" if secret else ""))
        return "\n".join(lines[:12])

    @staticmethod
    def _explained(world: World) -> set[str]:
        from .matter import settled
        return {m.world_card for m in settled(world) if isinstance(m, Quest) and m.world_card}

    def _beside_matter(self, id_: str) -> str:
        """A quest whose matter is told apart from it: without the teaser, which only invites new explanations."""
        card, data = self.cards[id_], self.data(id_)
        more = [("Reward", data.get("reward")), ("Deadline", data.get("deadline")), ("SECRET, unknown to the player; never state it outright", card.get("secrets") and self._secrets(card))]
        return f"- {card['name']} (quest)." + "".join(f" {label}: {str(value).rstrip('.')}." for label, value in more if value)

    def knowledge(self, world: World, said: str, told: str, budget: int, written: tuple[str | None, str | None] = (None, None), fits: list[str] = (), earlier: list[str] = ()) -> tuple[str, list[dict]]:
        """What of the world matters right now, cut from the end when room runs out. `said` and `told` are plain text.
        `fits`: cards that mean what the player wrote, best first. `earlier`: the texts before those two as they were written, newest first."""
        lines: list[str] = []
        sent: list[dict] = []
        used, done = 0, {k for k, c in self.cards.items() if c.get("use") in ("always", "editor_only")}
        done |= {p.world_card for g in ("characters", "locations") for p in getattr(world, g).values() if p.world_card and (g == "locations" and p is world.place or getattr(p, "here", False))}

        explained = self._explained(world)

        def tell(id_: str, why: str, full: bool = False, more: str = "") -> None:
            nonlocal used
            if id_ in done or id_ not in self.cards:
                return
            line = self._beside_matter(id_) if id_ in explained else (self.text(id_) if full else self.short(id_)) + more
            if used + tokens(line) > budget:
                if id_ in explained:
                    return
                line = self.short(id_) + more
                if used + tokens(line) > budget:
                    return
            done.add(id_)
            used += tokens(line)
            lines.append(line)
            sent.append({"id": id_, "kind": self.cards[id_]["type"], "name": self.name(id_), "why": why, "form": "full" if full else "short", "world": True})

        area = self.here(world)
        place = world.place
        if place and area and place.world_card == area[0]:
            facts = [f"{label}: {value.rstrip('.')}." for label, value in self._facts(self.cards[area[0]])
                     if value and label not in ("Terrain", "Climate", "Usual conditions", "Hazards", "Services")]
            if facts:
                lines.append(f"- About {place.name}: " + " ".join(facts))
                used += tokens(lines[-1])
        for id_ in area:
            tell(id_, "you are in it")
        for id_ in self.named_in(said, written[0])[:6]:
            tell(id_, "you named it", True)
        for id_ in [k for k in fits if k not in done][:3]:
            tell(id_, "fits what you wrote")
        for quest in world.quests.values():
            if quest.status in ("available", "active") and quest.world_card:
                tell(quest.world_card, "an open quest" if quest.status == "active" else "offered to you", True)
        for id_ in self.tied(world):
            tell(id_, "tied to somebody here", more=self.bound(world, id_))
        for id_ in self.by_type.get("event", {}):
            data = self.data(id_)
            spot, day = data.get("location"), data.get("day")
            if day is None and world.house("world.random_events", "on") == "off":
                continue
            if id_ not in world.happened and (not spot or spot in area) and (day is None or day == world.day) and (spot or day or len(self.by_type["event"]) <= 8):
                tell(id_, "may happen now", True)
        laws = [(k, [area.index(p) for p in self.data(k).get("applies_in", []) if p in area]) for k in self.by_type.get("law", {})]
        for id_, at in sorted((x for x in laws if x[1]), key=lambda x: min(x[1]))[:5]:
            tell(id_, "the law here", True)
        present = [p.world_card for p in world.characters.values() if p.here and p.world_card in self.cards]
        for id_ in present:
            for ref in (self.data(id_).get("race"), self.data(id_).get("culture"), *self.data(id_).get("factions", [])):
                tell(ref or "", f"{self.name(id_)} belongs to it")
        for id_ in self.named_in(told, written[1])[:10]:
            tell(id_, "came up in the story")
        # A law or a group stays with the narrator for a few replies, not only until its name falls out of the newest one.
        for id_ in list(dict.fromkeys(k for text in earlier for k in self.named_in(plain(text), text) if k not in done))[:6]:
            tell(id_, "came up a little earlier")
        if area:
            for id_ in [k for k in self.by_type.get("character", {}) if self.data(k).get("home") == area[0]][:8]:
                if self.data(id_).get("alive", True):
                    tell(id_, "usually found here")
            for id_, data in ((k, self.data(k)) for k in self.by_type.get("quest", {})):
                if data.get("status") == "available" and (data.get("start_location") == area[0] or data.get("giver") in present) and not any(q.world_card == id_ for q in world.quests.values()):
                    tell(id_, "can be found here")
            for data in [self.data(area[0])]:
                for way in data.get("exits", []):
                    tell(way.get("to", ""), "one step away")
            for id_ in [k for k in self.by_type.get("location", {}) if self.data(k).get("parent") == area[0]][:10]:
                tell(id_, "inside this place")
            for id_ in [k for k in self.by_type.get("creature", {}) if set(self.data(k).get("habitat", [])) & {*area}][:5]:
                tell(id_, "lives here")
        for id_ in [k for k, _ in laws if not self.data(k).get("applies_in")][:6]:
            tell(id_, "the law everywhere")
        return "\n".join(lines), sent


    def link(self, record: dict, id_: str) -> None:
        """Tie a record the story made to the card that was made from it."""
        record["world_card"], record["seed"] = id_, {}
        for name, value in self.fields(self.cards[id_]).items():
            if self._held(record, name) in ("", None, []):
                self._take(record, name, value)
            if name == "terms" or self._held(record, name) == value:
                record["seed"][name] = mark(self._held(record, name))


def waiting(state: dict) -> list[dict]:
    """What the story has found that the world doesn't have yet."""
    return [{"key": k, "type": GROUPS[g] or r.get("type", "lore"), "name": r["name"]} for g in ("locations", "characters", "factions", "found")
            for k, r in (state.get(g) or {}).items() if not r.get("world_card") and r.get("card") != "pending"]


def from_story(story: dict, world: World) -> tuple[dict, list[dict], dict[str, str]]:
    """A world made from what a story has recorded: (head, cards, key in the story -> card id)."""
    text = story["world"].strip()
    head = {"name": story["title"][:200], "summary": (text if len(text) <= 900 else text[:899].rsplit(" ", 1)[0] + "…") or f"The world of {story['title']}.", "suggested_rules": story["rules_mode"]}
    if story["tone"].strip():
        head["tone"] = story["tone"].strip()
    cards = [{"type": "lore", "id": "lore.setting", "name": "The setting", "summary": text[:299], "description": text, "use": "always", "origin": "author", "data": {}}] if len(text) > 900 else []
    atlas = Atlas("", head, [], {c["id"]: c for c in cards})
    made = atlas.grow(world)
    return head, [*cards, *made.values()], {k: c["id"] for k, c in made.items()}


def said_and_told(said: str, told: str) -> tuple[str, str]:
    return plain(said), plain(told)
