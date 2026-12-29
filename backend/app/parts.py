"""The tools and models the app can install: the list, its check, where everything goes, and what is here already.

A list can come from an AI by way of the player, so it is read like a stranger's file. It never holds commands, and
what the app does with a part (unpack it, add Python packages) is only ever what the app's own list says."""
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

LIST = json.loads((Path(__file__).parent / "install-list.json").read_text(encoding="utf-8"))
GROUPS = ("base", "story", "pictures", "videos")
ARCHIVES = ("zip", "tar.gz", "7z")
OWN_ONLY = {"python", "uv"}  # the app builds other tools with these, so a copy elsewhere on the PC doesn't do
KEPT_LISTS = 5
LARGEST = 200 * 10**9
# Where a source may send a download on to.
HOSTS = {
    "github.com": ("github.com", "codeload.github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"),
    "huggingface.co": ("huggingface.co", ".huggingface.co", ".hf.co"),
    "nodejs.org": ("nodejs.org",),
}
FORGE_DATA = "{forge_data}/"
DATA = "{data}"  # in a setting: the folder with the tools, wherever it is moved to

ID = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
FILE_NAME = re.compile(r"[A-Za-z0-9_][\w.+() -]{0,150}")
FOLDER = re.compile(r"(?:tools|models)/[a-z0-9][a-z0-9_-]{0,40}")
OLLAMA = re.compile(r"ollama:((?:hf\.co/[\w-][\w.-]*/|[\w-]+/)?[\w-][\w.-]*:[\w][\w.-]*)")  # hf.co: Ollama gets it from Hugging Face
MODEL_SETTINGS = ("models.narrator", "models.helper")
BUILD = re.compile(r"[a-z][a-z0-9_.-]{0,40}")  # names of a renderer, a parser or a parameter
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)


class BadList(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("This list can't be used: " + "; ".join(problems[:6]) + ("; and more" if len(problems) > 6 else "") + ".")


# --- the list ---

def by_id(data: dict) -> dict[str, dict]:
    return {c["id"]: c for c in data["components"]}


SHIPPED = by_id(LIST)
SETS = {key: value for c in LIST["components"] for key, value in c.get("sets", {}).items()}


def model_of(part: dict) -> str:
    return part["url"].removeprefix("ollama:")


def file_of(part: dict) -> str:
    return urlsplit(part["url"]).path.rsplit("/", 1)[-1]


def files_of(part: dict) -> list[dict]:
    """The files the app gets by itself for a model that Ollama can't download, each like a part of its own."""
    return [{**f, "id": part["id"]} for f in part.get("files", [])]


def web(url) -> str:
    """What is wrong with an address, or nothing."""
    if not isinstance(url, str) or len(url) > 500 or not url.isascii() or re.search(r"[\s\\]", url):
        return "isn't an address"
    try:
        at = urlsplit(url)
        port = at.port
    except ValueError:
        return "isn't an address"
    if at.scheme != "https" or not at.hostname or at.username or at.password or port or at.query or at.fragment:
        return "must be a plain https address"
    return ""


def _files(id_: str, c: dict, out: dict) -> list[str]:
    """A model in several files, and what Ollama is told when it puts them together. Only names and numbers."""
    files, build = c["files"], c.get("build", {})
    if not isinstance(files, list) or not 0 < len(files) <= 20 or not all(isinstance(f, dict) for f in files):
        return [f"{id_}: files isn't a list of files"]
    kept = []
    for f in files:
        size, sha = f.get("bytes"), f.get("sha256")
        if why := web(f.get("url")):
            return [f"{id_}: url of a file {why}"]
        if not (name := file_of(f)).endswith(".gguf") or not FILE_NAME.fullmatch(name) or RESERVED.fullmatch(name):
            return [f"{id_}: the files must be .gguf files"]
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            return [f"{id_}: bytes of a file isn't a size"]
        if sha is not None and not (isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha)):
            return [f"{id_}: sha256 of a file isn't a checksum"]
        kept.append({"url": f["url"], "bytes": size, **({"sha256": sha.lower()} if sha else {})})
    if len({file_of(f).lower() for f in kept}) < len(kept):
        return [f"{id_}: two files have the same name"]
    if len({_place(f["url"]).lower() for f in kept}) > 1:
        return [f"{id_}: the files come from different places"]
    if sum(f["bytes"] for f in kept) != out["bytes"]:
        return [f"{id_}: bytes isn't the size of all files together"]
    said = isinstance(build, dict) and build.get("parameters", {})
    if (not isinstance(build, dict) or not isinstance(said, dict) or len(said) > 30
            or not all(isinstance(build.get(k, "x"), str) and BUILD.fullmatch(build.get(k, "x")) for k in ("renderer", "parser"))
            or not all(BUILD.fullmatch(k) and isinstance(v, (int, float)) for k, v in said.items())):
        return [f"{id_}: build isn't something the app knows"]
    out |= {"files": kept, "build": {**{k: build[k] for k in ("renderer", "parser") if k in build}, "parameters": dict(said)}}
    return []


def _one(c, known: dict | None) -> tuple[dict, list[str]]:
    """The fields of one part that the app knows, and what is wrong with it."""
    if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not ID.fullmatch(c["id"]):
        return {}, ["a component has no proper id"]
    id_, wrong, out = c["id"], [], {"id": c["id"]}

    def text(key: str, longest: int, needed: bool = False) -> None:
        value = c.get(key)
        if value is None and not needed:
            return
        if not isinstance(value, str) or len(value) > longest or needed and not value.strip():
            wrong.append(f"{id_}: {key} is missing or too long")
        else:
            out[key] = value

    text("name", 120, True), text("version", 80, True), text("license", 120), text("note", 600), text("notice", 600), text("checked", 20)
    if c.get("group") not in GROUPS:
        wrong.append(f"{id_}: unknown group")
    if c.get("kind") not in (*ARCHIVES, "file", "ollama"):
        wrong.append(f"{id_}: unknown kind")
    size = c.get("bytes")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= LARGEST:
        wrong.append(f"{id_}: bytes isn't a size")
    out |= {"group": c.get("group"), "kind": c.get("kind"), "bytes": size, "default": c.get("default") is True, "url": c.get("url"), "folder": c.get("folder")}
    if (vram := c.get("min_vram_gb")) is not None:
        if isinstance(vram, (int, float)) and not isinstance(vram, bool) and 0 < vram < 1000:
            out["min_vram_gb"] = vram
        else:
            wrong.append(f"{id_}: min_vram_gb isn't a number")
    if (sha := c.get("sha256")) is not None:
        if isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha):
            out["sha256"] = sha.lower()
        else:
            wrong.append(f"{id_}: sha256 isn't a checksum")
    if c.get("page") is not None:
        if why := web(c["page"]):
            wrong.append(f"{id_}: page {why}")
        out["page"] = c["page"]
    needs = c.get("needs", [])
    if not isinstance(needs, list) or not all(isinstance(n, str) for n in needs):
        wrong.append(f"{id_}: needs isn't a list")
        needs = []
    out["needs"] = list(dict.fromkeys(needs))
    if wrong:
        return out, wrong

    if out["kind"] == "ollama":
        if not isinstance(out["url"], str) or not OLLAMA.fullmatch(out["url"]):
            wrong.append(f"{id_}: a model of Ollama is written as ollama:name:tag")
        if out["folder"] != "models/ollama":
            wrong.append(f"{id_}: models of Ollama go into models/ollama")
        if c.get("files") is not None and not wrong:
            wrong += _files(id_, c, out)
    elif why := web(out["url"]):
        wrong.append(f"{id_}: url {why}")
    elif known and not known["folder"].startswith("models/"):
        # Tools are programs. Only those the app has always known, in their place and used as before.
        if out["kind"] == "file" and known["kind"] != "file" or out["kind"] != "file" and known["kind"] == "file":
            wrong.append(f"{id_}: another kind of download than the app knows for it")
        if out["folder"] != known["folder"]:
            wrong.append(f"{id_}: belongs into {known['folder']}")
        if out["kind"] == "file" and file_of(out) != file_of(known):
            wrong.append(f"{id_}: the file must be {file_of(known)}")
        out["check"] = known["check"]
        if "after" in known:
            out["after"] = known["after"]
    else:
        name = file_of(out)
        if out["kind"] != "file" or not name.endswith(".safetensors") or not FILE_NAME.fullmatch(name) or RESERVED.fullmatch(name):
            wrong.append(f"{id_}: a model must be a .safetensors file, because older kinds can hold programs")
        if not isinstance(out["folder"], str) or not FOLDER.fullmatch(out["folder"]) or not out["folder"].startswith("models/") or out["folder"] == "models/ollama":
            wrong.append(f"{id_}: folder must be one inside models")
    if (sets := c.get("sets")) is not None and not wrong:
        if not isinstance(sets, dict):
            wrong.append(f"{id_}: sets isn't a list of settings")
        else:
            for key, value in sets.items():
                right = model_of(out) if key in MODEL_SETTINGS and out["kind"] == "ollama" else SHIPPED.get(id_, {}).get("sets", {}).get(key)
                if key not in SETS or value != right:
                    wrong.append(f"{id_}: may not change the setting {str(key)[:60]}")
            out["sets"] = dict(sets)
    return out, wrong


def checked(data) -> dict:
    """The list with only what the app knows. Raises BadList with everything that is wrong."""
    if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("components"), list):
        raise BadList(["it isn't an install list of this app"])
    if not 0 < len(data["components"]) <= 200:
        raise BadList(["it is empty or too long"])
    parts, wrong = {}, []
    for c in data["components"]:
        part, faults = _one(c, SHIPPED.get(c.get("id")) if isinstance(c, dict) and isinstance(c.get("id"), str) else None)
        wrong += faults
        if part and part["id"] in parts:
            wrong.append(f"{part['id']} is there twice")
        elif part:
            parts[part["id"]] = part
    for part in parts.values():
        wrong += [f"{part['id']}: needs {n[:40]}, which isn't in the list" for n in part["needs"] if n not in parts]
    wrong += [f"{id_} is missing, and the app needs it" for id_, c in SHIPPED.items() if id_ not in parts and not c["folder"].startswith("models/")]
    places: dict[str, str] = {}
    for part in parts.values():
        if part["kind"] == "file" and not wrong and (at := f"{part['folder']}/{file_of(part)}".lower()) in places:
            wrong.append(f"{part['id']} and {places[at]} would be the same file")
        elif part["kind"] == "file" and not wrong:
            places[at] = part["id"]
    if not wrong:
        try:
            ordered(parts, list(parts))
        except RecursionError:
            wrong.append("some components need each other in a circle")
    if wrong:
        raise BadList(wrong)
    made = data.get("made")
    return {"format": 1, "made": made if isinstance(made, str) and len(made) <= 20 else "", "components": list(parts.values())}


def ordered(parts: dict[str, dict], ids: list[str]) -> list[str]:
    """These and all they need, what is needed first."""
    out: dict[str, None] = {}

    def add(id_: str, above: tuple = ()) -> None:
        if id_ in above:
            raise RecursionError
        if id_ in out:
            return
        for n in needs(parts[id_]):
            add(n, (*above, id_))
        out[id_] = None
    for id_ in ids:
        add(id_)
    return list(out)


def needs(part: dict) -> list[str]:
    return [*part.get("needs", []), *(["ollama"] if part["kind"] == "ollama" else [])]


def found_in(text: str) -> dict:
    """The list in a whole answer of an AI, with or without a code block around it."""
    start, best = 0, None
    reader = json.JSONDecoder()
    while (at := text.find("{", start)) >= 0:
        try:
            value, start = reader.raw_decode(text, at)
        except (ValueError, RecursionError):
            start = at + 1
            continue
        if isinstance(value, dict) and "components" in value:
            best = value  # the last one: an answer may repeat the old list first
    if best is None:
        raise BadList(["there is no complete list in that text. Copy the whole answer"])
    return best


def owner(part: dict) -> str:
    """Who offers it: the place and the account there."""
    if part.get("files"):
        return _place(part["files"][0]["url"])
    if part["kind"] == "ollama":
        name = model_of(part)
        if name.startswith("hf.co/"):
            return "huggingface.co/" + name.split("/")[1]
        return "ollama:" + (name.split("/")[0] if "/" in name else "library")
    return _place(part["url"])


def _place(url: str) -> str:
    at = urlsplit(url)
    return f"{at.hostname}/{at.path.split('/')[1]}" if at.hostname in ("github.com", "huggingface.co") else at.hostname


def strange(part: dict, before: dict | None) -> str:
    """Why this source needs a tick of its own, or nothing."""
    url = part["files"][0]["url"] if part.get("files") else part["url"]
    if (part["kind"] != "ollama" or part.get("files")) and urlsplit(url).hostname not in HOSTS:
        return f"Comes from {urlsplit(url).hostname}, which the app doesn't know."
    if before is None:
        return f"New in the list, from {owner(part)}."
    if owner(part).lower() != owner(before).lower():
        return f"Now from {owner(part)}, before from {owner(before)}."
    return ""


def differences(old: dict, new: dict) -> list[dict]:
    before, after, out = by_id(old), by_id(new), []
    for id_ in dict.fromkeys([*before, *after]):
        a, b = before.get(id_), after.get(id_)
        changed = [k for k in ("name", "version", "url", "bytes", "sha256", "license", "notice", "folder", "needs", "sets", "default", "group", "min_vram_gb", "page", "files", "build") if (a or {}).get(k) != (b or {}).get(k)]
        if changed:
            show = lambda c: c and {k: c.get(k) for k in ("name", "version", "url", "bytes", "license", "notice")}  # noqa: E731
            out.append({"id": id_, "old": show(a), "new": show(b), "changed": changed, "strange": strange(b, a) if b else ""})
    return out


LIST = checked(LIST)  # in the same form as a pasted one, so that only real differences show


# --- where things are ---

def long(path: Path | str) -> str:
    """Tools hold paths longer than the 260 letters Windows allows without this."""
    text = os.path.abspath(path)
    return text if os.name != "nt" or text.startswith("\\\\") else "\\\\?\\" + text


def folder_size(path: Path) -> int:
    total = 0
    for place, _, names in os.walk(long(path)):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(place, n))
            except OSError:
                pass
    return total


def same_drive(a: Path, b: Path) -> bool:
    return os.stat(a).st_dev == os.stat(b).st_dev


class Places:
    """The folders under the data folder, and the two notes there: what is installed, and the lists."""

    def __init__(self, data: Path, work: Path):
        self.data, self.work = data.resolve(), work.resolve()
        self.notes, self.lists = self.data / "install.json", self.data / "install-list.json"

    def read(self) -> dict:
        """A file that can't be read right now is an error, not an empty one: the next write would forget everything."""
        try:
            said = json.loads(patient(lambda: self.notes.read_text(encoding="utf-8")))
        except (FileNotFoundError, NotADirectoryError):
            said = {}
        except ValueError:
            os.replace(self.notes, self.notes.with_name(self.notes.name + ".damaged"))
            said = {}
        return {"root": None, "installed": {}, "queue": [], "paused": False, "dismissed": False, **(said if isinstance(said, dict) else {})}

    def write(self, notes: dict) -> None:
        put(self.notes, notes)

    @property
    def root(self) -> Path:
        """The folder with tools and models. It is another one than the data folder if they were left behind in a move."""
        root = self.read()["root"]
        return Path(root) if root else self.data

    def fill(self, setting: str) -> str:
        """A folder in the settings, with {data} put in."""
        return str(Path(setting.replace(DATA, str(self.root), 1))) if setting.startswith(DATA) else setting

    def folder(self, part: dict) -> Path:
        if part["folder"].startswith(FORGE_DATA):
            return self.work / "forge" / part["folder"].removeprefix(FORGE_DATA)
        return self.root / part["folder"]

    def target(self, part: dict) -> Path:
        return self.folder(part) / file_of(part) if part["kind"] == "file" else self.folder(part)

    def note(self, path: Path) -> str:
        """As it is written down, so that a move or another drive letter doesn't break it."""
        forge = self.work / "forge"
        return FORGE_DATA + path.relative_to(forge).as_posix() if path.is_relative_to(forge) else path.relative_to(self.root).as_posix()

    def at(self, note: str) -> Path:
        """Raises ValueError for a path that leads out of the app's folders."""
        base, name = (self.work / "forge", note.removeprefix(FORGE_DATA)) if note.startswith(FORGE_DATA) else (self.root, note)
        path = (base / name).resolve()
        inside = [base] if note.startswith(FORGE_DATA) else [base / "tools", base / "models"]
        if not any(path != i.resolve() and path.is_relative_to(i.resolve()) for i in inside):
            raise ValueError(f"{note} isn't in a folder of the app")
        return path

    # --- the lists ---

    def _history(self) -> list[dict]:
        try:
            said = json.loads(patient(lambda: self.lists.read_text(encoding="utf-8")))["lists"]
            return [{"list": checked(x["list"]), "accepted": [str(a) for a in x.get("accepted", [])], "at": x.get("at", "")} for x in said][:KEPT_LISTS]
        except (FileNotFoundError, NotADirectoryError, ValueError, KeyError, TypeError):
            return []

    def current(self) -> dict:
        """The one in use. `accepted`: parts from a source the player has ticked."""
        kept = self._history()
        return {**(kept[0]["list"] if kept else LIST), "accepted": kept[0]["accepted"] if kept else [], "older": len(kept), "own": not kept}

    def use(self, new: dict, accepted: list[str]) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        put(self.lists, {"lists": [{"list": new, "accepted": accepted, "at": now}, *self._history()][:KEPT_LISTS]})

    def back(self) -> None:
        """To the list before; after the oldest one, that is the app's own."""
        if kept := self._history()[1:]:
            put(self.lists, {"lists": kept})
        else:
            self.lists.unlink(missing_ok=True)


def patient(work, waits: tuple = (0.05, 0.1, 0.2, 0.5, 1)):
    """Windows says no while a virus scanner, or another part of the app, still has the file open."""
    for wait in (*waits, None):
        try:
            return work()
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def put(file: Path, value: dict) -> None:
    """Written beside the old one and then put in its place, so that there is always a whole one."""
    file.parent.mkdir(parents=True, exist_ok=True)
    new = file.with_name(file.name + ".new")
    with open(new, "w", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=1)
        out.flush()
        os.fsync(out.fileno())
    patient(lambda: os.replace(new, file))


# --- what this PC has already ---

WEIGHTS = ".safetensors"
KINDS_OF_FOLDER = {  # names other programs give their folders
    "diffusion_models": "diffusion_models", "unet": "diffusion_models", "checkpoints": "diffusion_models", "stable-diffusion": "diffusion_models",
    "text_encoders": "text_encoders", "text_encoder": "text_encoders", "clip": "text_encoders", "vae": "vae", "loras": "loras", "lora": "loras",
    "frame_interpolation": "frame_interpolation",
}


def forge_python(folder: Path) -> Path | None:
    return next((p for p in (folder / "venv" / "Scripts" / "python.exe", folder / "python" / "python.exe") if p.is_file()), None)


def ollama_app() -> Path | None:
    """The normal Ollama of this PC, also while it is closed."""
    own = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    if own.is_file():
        return own.parent
    return Path(found).parent if (found := shutil.which("ollama")) else None


def files_in(folders: list[Path], ends: str = WEIGHTS, seconds: float = 20) -> list[tuple[Path, int]]:
    out, seen, deadline = [], set(), time.monotonic() + seconds
    for folder in folders:
        for place, below, names in os.walk(folder):
            if time.monotonic() > deadline:
                return out
            real = os.path.normcase(os.path.realpath(place))
            if real in seen:
                below.clear()
                continue
            seen.add(real)
            for n in names:
                if n.lower().endswith(ends):
                    try:
                        out.append((Path(place, n), os.path.getsize(os.path.join(place, n))))
                    except OSError:
                        pass
    return out


def same_file(part: dict, path: Path, size: int) -> bool:
    """By size and name. People add something to the names, which is fine; but sister models have the same size, so the size alone says nothing."""
    listed = Path(file_of(part).lower())
    return size == part["bytes"] and path.suffix.lower() == listed.suffix and listed.stem in path.stem.lower()


def pick_file(part: dict, files: list[tuple[Path, int]]) -> tuple[Path, int] | None:
    """The one with exactly the listed name first."""
    hits = [f for f in files if same_file(part, *f)]
    return next((f for f in hits if f[0].name.lower() == file_of(part).lower()), hits[0] if hits else None)


def on_this_pc(parts: dict[str, dict], places: Places, values, models: list[str], ollama_up: bool) -> dict[str, str]:
    """id -> where it was found, for what the app didn't install. Only looks."""
    from .comfy import more_folders
    out: dict[str, str] = {}
    forge, comfy = Path(places.fill(values["images.forge_folder"]) or "-"), Path(places.fill(values["videos.comfy_folder"]) or "-")
    inside = lambda p: p.resolve().is_relative_to(places.root / "tools")  # noqa: E731
    if ollama_up:
        out["ollama"] = "running"
    elif app := ollama_app():
        out["ollama"] = str(app)
    if (forge / "launch.py").is_file() and forge_python(forge) and not inside(forge):
        out["forge"] = str(forge)
        for home in (places.work / "forge", forge):
            if "krea2-edit" in parts and (addon := home / "extensions" / Path(parts["krea2-edit"]["folder"]).name).is_dir():
                out["krea2-edit"] = str(addon)
                break
    if (comfy / "ComfyUI" / "main.py").is_file() and not inside(comfy):
        out["comfyui"] = out["7zr"] = str(comfy)
    if sys.version_info >= (3, 11):
        out["python"] = sys.base_prefix
    for id_, program in (("node", "node"), ("uv", "uv")):
        if where := shutil.which(program):
            out[id_] = where
    lower = {m.lower() for m in models}
    out |= {id_: "in Ollama" for id_, p in parts.items() if p["kind"] == "ollama" and model_of(p).lower() in lower}
    extra = values["images.extra_model_folder"]
    look = [Path(extra).parent if Path(extra).name.lower() in KINDS_OF_FOLDER else Path(extra)] if extra else []
    look += [forge / "models", comfy / "ComfyUI" / "models"]
    look += [p for name, folders in more_folders(comfy / "ComfyUI" / "extra_model_paths.yaml").items() if name in KINDS_OF_FOLDER for p in folders]
    files = files_in([p for p in look if p.is_dir() and not p.resolve().is_relative_to(places.root / "models")])
    for id_, part in parts.items():
        if part["kind"] == "file" and part["folder"].startswith("models/"):
            if hit := pick_file(part, files):
                out[id_] = str(hit[0])
    return out
