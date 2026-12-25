"""Loads a rules pack and refuses one the app can't play."""
import json
from functools import cached_property, lru_cache
from pathlib import Path

from . import items as things
from .dice import names

FORMAT = 1
FOLDER = Path(__file__).parent.parent / "packs"

TABLE = ("rage_count", "rage_damage", "masteries", "bardic_die", "channel", "wild_shape", "second_wind", "martial", "focus_points", "swift",
         "favored_enemies", "sneak", "sorcery_points", "invocations")
KNOWN = {"level", "pb", "str", "dex", "con", "int", "wis", "cha", "str_score", "choice_score", "spell", "caster_spell", "slot", "up", "tier", "slots", "cantrips", "prepared",
         "mark_die", "target_type", "rounds", "all", "half", *TABLE}
MODS = {"adv", "dis", "bonus", "damage", "resist", "immune", "immune_condition", "ac", "ac_base", "ac_min", "speed", "prof", "spell", "no_spells", "attackers_adv",
        "attackers_dis", "attackers_bonus", "attackers_adv_dark", "swap_ability", "attacks", "no_reactions", "floor_total", "floor_die", "ability", "half_prof", "rescue", "spell_lists",
        "extra_target", "cantrips", "intervention_wish", "heal_bonus", "max_heal", "beast_spells", "ward", "ward_resist", "free_cast", "crit", "death_crit", "martial_arts", "evasion",
        "damage_type", "one_thing", "aura", "steady", "sees_unseen", "sees_dark", "sense", "mark_die", "lore", "multiattack_defense", "spread_mark", "no_attackers_adv", "attunement",
        "scrolls", "save_charge", "two_turns", "hp", "metamagic", "free_metamagic", "resist_choice", "no_concentration", "auto_save", "ritual_book", "swap_on_short_rest", "potent_cantrip",
        "sculpt", "trance", "no_sleep", "hide_anywhere", "lucky", "damage_twice", "punch_and_grab", "min_damage_die", "two_weapon", "pierce", "spell_recall", "max_dice", "familiar_dc",
        "attack_ability", "push", "no_heal", "resist_die", "seen", "shillelagh", "lose_turn", "each_turn", "marked", "sanctuary", "natural_weapons", "magic_weapon", "images", "dis_vs_caster",
        "wisdom_or_lose_turn", "blink", "no_attack", "haste", "resist_type_choice", "one_attack", "gone", "gone_melee", "no_melee", "confused", "death_ward", "dominated", "thorns", "healed_max",
        "spell_ward", "score", "fleet_step", "max_hp", "bond", "reduce_harm",
        "no_crit", "ac_ranged", "resist_ranged", "vulnerable", "free_shield", "speed_min", "quiet_armor", "hit_die_double", "hit_die_max", "regen", "fist_die", "pb", "might"}


class PackError(Exception):
    pass


class Pack:
    def __init__(self, folder: Path):
        self.folder = folder
        self.info = self._read("pack")
        if self.info.get("format") != FORMAT:
            raise PackError(f"The rules pack {folder.name} uses format {self.info.get('format')}; this app reads format {FORMAT}.")
        for name in self.info["files"]:
            setattr(self, name, self._read(name))
        self.items = things.expand(self.items, self.equipment)
        self.check()

    def _read(self, name: str) -> dict:
        try:
            return json.loads((self.folder / f"{name}.json").read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise PackError(f"{self.folder.name}/{name}.json can't be read: {exc}") from exc

    # --- checking ---

    def nodes(self):
        """Every bit of rules text that has effects, as (where, node)."""
        for group in ("features", "feats", "invocations", "metamagic", "items"):
            yield from ((f"{group}/{k}", v) for k, v in getattr(self, group).items())
        for key, kind in self.species.items():
            yield from ((f"species/{key}/{t['id']}", t) for t in kind["traits"])

    def check(self) -> None:
        problems = []

        def formula(where, text):
            try:
                if unknown := names(text) - KNOWN:
                    problems.append(f"{where}: unknown {', '.join(sorted(unknown))} in {text}")
            except (ValueError, SyntaxError) as exc:
                problems.append(f"{where}: {exc}")

        def walk(where, x):
            if isinstance(x, list):
                for y in x:
                    walk(where, y)
            if not isinstance(x, dict):
                return
            if "k" in x and x["k"] not in MODS:
                problems.append(f"{where}: unknown effect {x['k']}")
            if x.get("k") == "spell":
                problems.extend(f"{where}: unknown spell {s}" for s in x["ids"] if s not in self.spells)
            for name in ("value", "max", "short", "count", "dc", "hp", "ac", "damage", "attack", "minutes", "die"):
                v = x.get(name)
                if isinstance(v, str) and v not in ("table", "all", "half", "full", "double", "zero", "swift", "spell", "str_score", "choice_score", "none") and not v.startswith("to:"):
                    formula(where, v)
            for v in x.values():
                walk(where, v)

        for where, node in self.nodes():
            walk(where, node)
        for key, node in self.items.items():
            problems.extend(f"items/{key}: unknown spell {s['id']}" for s in node.get("spells", []) if s["id"] not in self.spells)
            problems.extend(f"items/{key}: unknown equipment {r}" for r in [*node.get("bases", []), *([node["ref"]] if node.get("ref") else [])] if r not in self.equipment)
            if dawn := node.get("charges", {}).get("dawn"):
                if dawn != "all":
                    formula(f"items/{key}", dawn)
        for key, spell in self.spells.items():
            for name in ("ops", "rider", "on"):
                walk(f"spells/{key}", spell.get(name))
        for key, cls in self.classes.items():
            for row in cls["table"].values():
                problems.extend(f"classes/{key}: unknown feature {f}" for f in row["features"] if f not in self.features)
            for sub in cls["subclasses"]:
                for row in self.subclasses[sub]["levels"].values():
                    problems.extend(f"subclasses/{sub}: unknown feature {f}" for f in row if f not in self.features)
            for bundle in cls["equipment"]:
                problems.extend(f"classes/{key}: unknown equipment {i}" for i, _ in bundle["items"] if i not in self.equipment)
        if problems:
            raise PackError(f"The rules pack {self.folder.name} has errors:\n" + "\n".join(problems[:20]))

    # --- looking things up ---

    @cached_property
    def by_name(self) -> dict[str, str]:
        """Names of equipment, as people write them, to their id."""
        out = {}
        for key, item in self.equipment.items():
            name = item["name"].casefold()
            out |= {name: key, name.removesuffix(" armor"): key, key.replace("-", " "): key}
        return out | {"shield": "shield", "sword": "longsword", "axe": "handaxe", "bow": "shortbow", "staff": "quarterstaff", "knife": "dagger", "crossbow": "light-crossbow",
                      "hammer": "warhammer", "great sword": "greatsword", "long sword": "longsword", "short sword": "shortsword", "great axe": "greataxe"}

    def find_item(self, name: str) -> str:
        """The equipment behind an item's name: "Old iron dagger" is a dagger."""
        words = " ".join(name.casefold().replace("-", " ").split())
        if words in self.by_name:
            return self.by_name[words]
        ends = [n for n in self.by_name if words.endswith(" " + n) or words.endswith(" " + n + "s") or words == n + "s"]
        key = self.by_name[max(ends, key=len)] if ends else ""
        return key if key and (self.equipment[key].get("weapon") or self.equipment[key].get("armor")) else ""

    @cached_property
    def magic_names(self) -> dict[str, str]:
        return {things.plain(n): k for k, i in self.items.items() if not i.get("group") for n in (i["name"], *i.get("aliases", []))}

    @cached_property
    def spell_names(self) -> dict[str, str]:
        return {things.plain(s["name"]): k for k, s in self.spells.items()}

    @cached_property
    def _named(self) -> dict[str, str]:
        return {}

    def named_magic(self, name: str) -> str:
        """The magic item a name in the story means, or nothing."""
        if name not in self._named:
            if len(self._named) > 5000:
                self._named.clear()
            self._named[name] = things.named(self, name)
        return self._named[name]

    def magic(self, id_: str) -> dict | None:
        """A magic item by its id. A scroll is one for each spell, so those are made on the spot."""
        kind, _, spell = id_.partition(":")
        if kind == "spell-scroll" and spell in self.spells:
            return things.scroll(self, spell)
        return self.items.get(id_)

    @cached_property
    def weapon_refs(self) -> set[str]:
        return {k for k, e in self.equipment.items() if e.get("weapon")}

    @cached_property
    def monster_names(self) -> dict[str, str]:
        out = {m["name"].casefold(): k for k, m in self.monsters.items()}
        return out | {"goblin": "goblin-warrior", "hobgoblin": "hobgoblin-warrior", "bugbear": "bugbear-warrior", "kobold": "kobold-warrior", "gnoll": "gnoll-warrior",
                      "thug": "tough", "knight": "knight", "orc": "tough", "soldier": "guard", "guardsman": "guard", "highwayman": "bandit", "robber": "bandit", "archer": "scout",
                      "wizard": "mage", "witch": "mage", "sorcerer": "mage", "zealot": "cultist", "bear": "brown-bear", "snake": "venomous-snake", "vampire": "vampire", "dragon": "young-red-dragon"}

    def find_monster(self, *names: str) -> str:
        for name in names:
            words = f" {' '.join(name.casefold().replace('-', ' ').split())} "
            fits = [n for n in self.monster_names if f" {n} " in words or f" {n}s " in words]
            if fits:
                key = self.monster_names[max(fits, key=len)]
                if key in self.monsters:
                    return key
        return ""


@lru_cache(maxsize=None)
def load(name: str = "srd-5.2.1") -> Pack:
    return Pack(FOLDER / name)
