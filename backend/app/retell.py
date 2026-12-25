"""What was, for whoever comes back to a story, and the whole of it as a book. Nothing here asks a model, and nothing the player doesn't know gets in."""
import base64
import html
import re
from datetime import datetime, timezone
from pathlib import Path

from .facts import TO_SETTLE
from .memory import key_of, scenes, told
from .world import World

MARKS = re.compile(r"\*\*([^\s*](?:[^*\n]*[^\s*])?)\*\*|\*([^\s*](?:[^*\n]*[^\s*])?)\*")
CHAPTER = 6  # replies a chapter has at least


def _end_of(text: str, most: int = 420) -> str:
    """The last whole sentences of a passage."""
    text = " ".join(MARKS.sub(lambda m: m[1] or m[2], text).split())
    if len(text) <= most:
        return text
    cut = text[-most:]
    begin = re.search(r"[.!?…][\"”»]?\s+(?=\S)", cut)
    return cut[begin.end():] if begin else "…" + cut[cut.index(" ") + 1:] if " " in cut else cut


def so_far(story: dict, memories: dict) -> dict:
    """Where things stand, from what is saved."""
    world = World.model_validate(story["state"])
    turns = told(story["turns"])
    newest = next((memories[k]["text"] for a, b in reversed(scenes(turns)) if (k := key_of(turns[a:b])) in memories and memories[k]["text"]), "")
    last = next((t for t in reversed(story["turns"]) if t["kind"] in ("narrator", "opening")), None)
    written = [v["created_at"] for v in last["versions"]] if last and last["kind"] == "narrator" else []
    hours = (datetime.now(timezone.utc) - datetime.fromisoformat(max(written))).total_seconds() / 3600 if written else 0
    return {
        "hours": round(hours, 1), "place": world.location, "when": world.clock(), "summary": newest, "last": _end_of(last["text"]) if last else "",
        "with": [p.name for p in world.characters.values() if p.here and p.alive],
        "quests": [{"name": q.name, "objective": q.objective} for q in world.quests.values() if q.status == "active"],
        "open": [f.text for f in world.facts.values() if f.kind in TO_SETTLE and f.state == "open"],
    }


def _prose(text: str) -> str:
    whole = MARKS.sub(lambda m: f"<strong>{m[1]}</strong>" if m[1] else f"<em>{m[2]}</em>", html.escape(text))
    return "".join(f"<p>{p.strip()}</p>" for p in re.split(r"\n\s*\n", whole) if p.strip()).replace("\n", "<br>")


def _picture(path: Path, words: str) -> str:
    data = path.read_bytes()
    kind = "jpeg" if data[:2] == b"\xff\xd8" else "webp" if data[8:12] == b"WEBP" else "png"
    return f'<img alt="{html.escape(words, quote=True)}" src="data:image/{kind};base64,{base64.b64encode(data).decode()}">'


def pictures_of(story: dict, images: list[dict], path) -> dict[int, list[Path]]:
    """Finished pictures of scenes, at their entries."""
    here = {t["id"] for t in story["turns"]}
    out: dict[int, list[Path]] = {}
    for i in images:
        if i["status"] == "done" and i["kind"] in ("entry", "scene") and i["turn_id"] in here and (file := path(i["id"])).is_file():
            out.setdefault(i["turn_id"], []).append(file)
    return out


def book(story: dict, pictures: dict[int, list[Path]], cover: Path | None) -> str:
    """One page that opens anywhere, without the app and without the internet. A new day begins a new chapter."""
    name, parts, day, replies = html.escape(story["player"]["name"]), [], None, CHAPTER
    chapters = 0
    for t in story["turns"]:
        version = t["versions"][t["active_version"]]
        state = version["state_snapshot"] or {}
        tells = t["kind"] in ("narrator", "opening")
        if tells:
            now = state.get("day") or day or 1
            if now != day and (replies >= CHAPTER or not chapters):
                chapters += 1
                place = html.escape(state.get("location") or "")
                parts.append(f"{'</section>' if chapters > 1 else ''}<section><h2>Day {now}{f'<small>{place}</small>' if place else ''}</h2>")
                replies = 0
            day, replies = now, replies + 1
        elif not chapters:
            chapters, day, replies = 1, 1, 0
            parts.append("<section><h2>Day 1</h2>")
        if t["kind"] == "say":
            lines = (version["meta"] or {}).get("lines") or []
            said = [(f"{name} to {html.escape(x['name'])}" if x.get("to") else name, x["text"]) for x in lines] or [(name, t["text"])]
            parts.append("".join(f'<p class="me"><b>{who}:</b> “{html.escape(text)}”</p>' for who, text in said))
        elif t["kind"] == "do":
            parts.append(f'<p class="me">{html.escape(t["text"])}</p>')
        else:
            parts.append(_prose(t["text"]))
        parts += [f"<figure>{_picture(p, 'A picture of this scene')}</figure>" for p in pictures.get(t["id"], [])]
    title = html.escape(story["title"])
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{title}</title><style>{STYLE}</style></head><body>'
            f'<header>{_picture(cover, "Cover") if cover else ""}<h1>{title}</h1><p>The story of {name}</p></header>{"".join(parts)}{"</section>" if chapters else ""}</body></html>')


STYLE = """body{max-width:38rem;margin:0 auto;padding:2rem 1.2rem 4rem;font:1.12rem/1.65 Georgia,"Times New Roman",serif;color:#1d1b18;background:#fbf9f4}
header{text-align:center;margin:3rem 0 4rem}h1{font-size:2.4rem;line-height:1.2}h2{margin:3.5rem 0 1.5rem;text-align:center}h2 small{display:block;font-size:1rem;font-weight:400;font-style:italic}
p{margin:0 0 1em}.me{margin:1.4em 0 1.4em 1.4rem;padding-left:.9rem;border-left:2px solid #b9a77f;font-style:italic}img{max-width:100%;height:auto;border-radius:4px}figure{margin:1.8rem 0;text-align:center}
@media print{body{max-width:none;padding:0;background:none;font-size:11.5pt}header{min-height:85vh;break-after:page}section+section{break-before:page}figure,.me{break-inside:avoid}h2{break-after:avoid}img{max-height:20cm}}
@media screen and (prefers-color-scheme:dark){body{color:#ddd8ce;background:#181a1e}}"""
