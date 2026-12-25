"""Magic items as the rules pack writes them, turned into abilities of whoever carries the thing.

An entry of items.json may have, besides its name, rarity and text:
  mods      what it changes while in use; `"item": true` ties one to this very weapon
  charges   {"max", "dawn": what comes back each morning, "last": what happens after the last one}
  spells    [{"id", "cost", "level", "steps", "dc", "attack", …}] cast from it
  acts      other things to do with it; `daily`, `short` or `hours` limit how often, `consume` uses it up
  hit       effects of every hit with this weapon; riders: those to choose; on: what it does by itself
  ref/bases the ordinary weapon or armor it is, and what else it can be
  carried   works without being worn or held, like a potion
  variants  kinds of it, each an item of its own
"""
import re
from copy import deepcopy

ATTUNED = 3
SCROLL = {0: (13, 5), 1: (13, 5), 2: (13, 5), 3: (15, 7), 4: (15, 7), 5: (17, 9), 6: (17, 9), 7: (18, 10), 8: (18, 10), 9: (19, 11)}
SCROLL_RARITY = ("Common", "Common", "Uncommon", "Uncommon", "Rare", "Rare", "Very Rare", "Very Rare", "Very Rare", "Legendary")


def expand(items: dict, equipment: dict) -> dict:
    """Every kind of an item as its own entry, and lists of what a weapon or armor can be written out."""
    out = {}
    for key, node in items.items():
        kinds = node.pop("variants", None)
        if kinds:
            out[key] = {k: v for k, v in node.items() if k in ("name", "rarity", "attunement", "kind", "text")} | {"by": "app", "group": True}
            for sub, more in kinds.items():
                out[f"{key}-{sub}"] = {**deepcopy(node), **more}
        else:
            out[key] = node
    for node in out.values():
        if isinstance(node.get("bases"), str):
            node["bases"] = bases(node["bases"], equipment)
        if node.get("bases") and not node.get("ref"):
            node["ref"] = "longsword" if "longsword" in node["bases"] else node["bases"][0]
        if node.get("kind") == "staffs":
            node.setdefault("ref", "quarterstaff")
    return out


def bases(kind: str, equipment: dict) -> list[str]:
    match kind:
        case "ammunition":
            return ["arrows", "bolts", "bullets-sling", "needles"]
        case "any" | "melee":
            return [k for k, e in equipment.items() if (w := e.get("weapon")) and not (kind == "melee" and w.get("ranged"))]
    kinds = {"armor": ("light", "medium", "heavy"), "metal": ("medium", "heavy")}[kind]
    return [k for k, e in equipment.items() if (a := e.get("armor")) and a["kind"] in kinds and not (kind == "metal" and k == "hide-armor")]


def scroll(pack, spell_id: str) -> dict:
    spell = pack.spells[spell_id]
    dc, attack = SCROLL[spell["level"]]
    return {"name": f"Scroll of {spell['name']}", "rarity": SCROLL_RARITY[spell["level"]], "attunement": False, "kind": "wondrous-items", "by": spell["by"], "carried": True, "scroll": spell_id,
            "text": f"A spell scroll that holds {spell['name']}. Whoever has the spell on their list can read it once, without components; then it crumbles to dust.\n\n{spell['text']}",
            "spells": [{"id": spell_id, "level": spell["level"], "dc": dc, "attack": attack, "consume": True}] if not (spell.get("on") or spell.get("rider")) else []}


def plain(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+' ]", " ", name.casefold().replace("’", "'")).split())


def named(pack, name: str) -> str:
    """The magic item behind a name in the story, or nothing: "Old Flame Tongue longsword" is a flame tongue."""
    known = pack.magic_names
    for text in (name, re.sub(r"\(.*?\)", " ", name)):  # "Wand of Web (7 charges)", but also "Feather Token (Whip)"
        words = re.sub(r"^((a|an|the|\d+x?) )+", "", plain(text)).replace("potions of", "potion of").replace("scrolls of", "scroll of")
        if words in known:
            return known[words]
    if "scroll" in name.casefold():
        words = plain(name)
    if m := re.search(r"\b(?:spell )?scroll (?:of )?(?:the )?(.+)$", words):
        return f"spell-scroll:{found}" if (found := pack.spell_names.get(m[1])) else ""
    if m := re.search(r"\+([123])", words):
        rest = " ".join(words.replace(m[0], " ").split())
        if rest.rstrip("s") in ("arrow", "bolt", "crossbow bolt", "sling bullet", "needle"):
            return f"ammunition-{m[1]}"
        gear = pack.equipment.get(pack.find_item(rest), {})
        group = "weapon" if gear.get("weapon") else "" if not gear.get("armor") else "shield" if gear["armor"]["kind"] == "shield" else "armor"
        return f"{group}-{m[1]}" if group else ""
    for low in sorted((k for k in known if k in words), key=len, reverse=True):
        before, _, after = f" {words} ".partition(f" {low} ")
        if len(before) + len(after) >= len(words) + 2:
            continue  # only part of a word
        rest = f"{before} {after}".strip()
        if rest in pack.by_name or (" " in low and not after.strip()):
            return known[low]
    return ""


def of(pack, item) -> tuple[str, dict]:
    """(id, entry) of what it is, or empty."""
    id_ = item.magic or pack.named_magic(item.name)
    return (id_, node) if (node := pack.magic(id_)) else ("", {})


def ref_of(pack, item) -> str:
    """The ordinary weapon, armor or other equipment it is."""
    if item.ref:
        return item.ref
    _, node = of(pack, item)
    found = pack.find_item(item.name)
    return found if found and (not node.get("ref") or found in node.get("bases", ())) else node.get("ref") or found


def grants(build) -> list[tuple[str, object, dict]]:
    """(key, item, ready entry) of all magic things that work now. Sets who is attuned to what on the build."""
    pack, found = build.pack, []
    for key, item in build.items.items():
        id_, node = of(pack, item)
        if node:
            found.append((key, item, node, ref_of(pack, item) in build.weapon_refs))
    limit = max([ATTUNED, *(m["value"] for g in build.grants for m in g.node.get("mods", []) if m["k"] == "attunement" and build.level >= m.get("level", 1))])
    want = [key for key, item, node, _ in found if node.get("attunement") and item.equipped] + [key for key, item, node, weapon in found if node.get("attunement") and weapon and not item.equipped]
    build.attuned, build.unattuned = want[:limit], [k for k in want[limit:] if build.items[k].equipped]
    build.attune_limit = limit
    out = []
    for key, item, node, weapon in found:
        if node.get("attunement") and key not in build.attuned:
            continue
        if item.equipped or node.get("carried"):
            out.append((key, item, ready(pack, key, item, node)))
        elif weapon:  # what it does as a weapon counts as soon as it is drawn
            made = ready(pack, key, item, node)
            made = {k: v for k, v in made.items() if k in ("name", "hit", "riders", "groups", "pools", "ammo", "by", "note")} | {"mods": [m for m in made.get("mods", []) if m.get("_item")]}
            out.append((key, item, made))
    return out


def pools(pack, key: str, item, node: dict) -> dict[str, dict]:
    """Everything about it that is counted."""
    main, out = f"item:{key}", {}
    if c := node.get("charges"):
        out[main] = {"short": 0, **c, "name": f"{item.name} charges", "item": key}
    for group in ("spells", "acts", "riders", "on"):
        for x in node.get(group, []):
            if limit := {k: x[k] for k in ("daily", "short", "hours", "long", "total") if k in x}:
                how = next(iter(limit))
                name = x.get("name") or (pack.spells[x["id"]]["name"] if group == "spells" else x["id"].replace("-", " "))
                out[f"{main}.{x['id']}"] = {"max": x.get("times", limit[how] if how != "hours" else 1), "short": 1 if how == "short" else 0, "name": f"{item.name}: {name.lower()}", "item": key,
                                           **({"dawn": "all"} if how == "daily" else {"hours": limit[how]} if how == "hours" else {"long": True} if how == "long" else {}), **({"last": x["last"]} if "last" in x else {})}
    return out


def ready(pack, key: str, item, node: dict) -> dict:
    """The entry with ids of its own, so that two wands don't share their charges."""
    main = f"item:{key}"
    out = {"mods": [], **deepcopy({k: v for k, v in node.items() if k not in ("text", "spells", "charges", "bases")})}
    counted = out["pools"] = pools(pack, key, item, node)

    def tie(x):
        if isinstance(x, list):
            for y in x:
                tie(y)
        elif isinstance(x, dict):
            if x.pop("item", None) is True:
                x["_item"] = key
            if x.pop("other_weapons", None):
                x["_not_item"] = key
            for y in x.values():
                tie(y)

    tie([out[k] for k in ("mods", "acts", "riders", "on", "hit", "ammo") if k in out])

    def spend(x):
        own, n = f"{main}.{x['id']}", x.pop("spend", 0)
        x["spend"] = {own: 1} if own in counted else {main: n} if n else {}

    acts = []
    for s in node.get("spells", []):
        spell = pack.spells[s["id"]]
        a = {"id": s["id"], "name": f"{spell['name']} ({item.name.lower()})", "cost": s.get("time", spell["cost"]), "casts": s["id"], "level": s.get("level", spell["level"]), "ops": [], "spend": s.get("cost", 0),
             "dc": s.get("dc", node.get("dc")), "attack": s.get("attack", node.get("attack")), **{k: s[k] for k in ("steps", "self", "free_concentration", "consume", "only", "note") if k in s}}
        spend(a)
        acts.append(a)
    for a in out.get("acts", []):
        a.setdefault("cost", "action")
        a.setdefault("dc", node.get("dc"))
        spend(a)
        if a.get("consume"):
            a["name"] = a.get("name") or (f"Drink or give: {item.name}" if a.get("target") == "ally" and a["cost"] == "bonus" else f"Use: {item.name}")
        acts.append(a)
    for a in acts:
        a |= {"id": f"{key}-{a['id']}", "item": key, "label": a.get("label") or (item.name if a.get("consume") or not a.get("name") else a["name"])}
        a["name"] = a.get("name") or f"Use: {item.name}"
        if node.get("scroll"):
            a["scroll"] = True
    if not acts and node["by"] == "story" and not node.get("group"):
        acts.append({"id": f"{key}-use", "name": f"Use: {item.name}", "label": item.name, "cost": "action", "item": key, "spend": {}, "ops": [{"op": "tell_item"}], "text": " ".join(node["text"].split())[:600]})
    out["acts"] = acts
    for group in ("riders", "on"):
        for x in out.get(group, []):
            spend(x)
            x["id"] = f"{key}-{x['id']}"
            if group == "riders" and "_item" not in x and not x.get("any_weapon"):
                x["_item"] = key
            if group == "on":
                x["pool"] = main
    return out


def new_day(pack, inventory: dict, used: dict[str, int], now: int, throw) -> None:
    """Dawns that have passed since the last look give charges back; other things after their own time."""
    day = (now - 360) // 1440
    dawns = min(30, max(0, day - used.get("dawn", day)))
    used["dawn"] = day
    for key, item in inventory.items():
        _, node = of(pack, item)
        for id_, p in pools(pack, key, item, node).items() if node else ():
            if not used.get(id_):
                continue
            if p.get("hours") and now >= used.get(f"{id_}@", 0):
                used[id_] = 0
            for _ in range(dawns if p.get("dawn") else 0):
                used[id_] = 0 if p["dawn"] == "all" else max(0, used[id_] - throw(p["dawn"]))
    for id_ in [i for i in used if i.startswith("item:") and i[5:].split(".")[0].rstrip("@") not in inventory]:
        del used[id_]
