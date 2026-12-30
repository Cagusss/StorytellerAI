"""A zip with the app for a new computer: without tools, models and anything that only means something on this PC."""
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from .config import DB_NAME, ROOT, Config
from .storage import files, nearest
from .store import Invalid

# Folders and addresses of this PC.
PRIVATE = ("images.forge_folder", "images.extra_model_folder", "images.forge_url", "videos.comfy_folder", "videos.comfy_url", "voices.comfy_folder", "voices.comfy_url", "models.ollama")
SETTINGS = "package-settings.json"
TOP = "StorytellerAI"
THIS_PC = "this-pc.json"  # folders of this PC for settings that nobody set. Never part of a package or a release
APP = ("run.py", "image_server.py", "start.bat", "start-images.bat", "README.md", "README.txt", "backend/requirements.txt",
       "frontend/index.html", "frontend/package.json", "frontend/package-lock.json", "frontend/vite.config.ts", "frontend/tsconfig.json")
FOLDERS = ("backend/app", "frontend/src", "frontend/public", "frontend/dist", "licenses", "worlds")


def app_files(root: Path) -> list[Path]:
    out = [root / n for n in APP if (root / n).is_file()]
    for name in FOLDERS:
        out += [p for p in sorted((root / name).rglob("*")) if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    return out


def sizes(config: Config) -> dict:
    folder = config.db_path.parent
    return {"app": sum(p.stat().st_size for p in app_files(ROOT)), "stories": config.db_path.stat().st_size + sum((folder / n).stat().st_size for n in files(folder) if n.parts[0] in ("images", "voices"))}


def make(config: Config, store, stories: bool, root: Path = ROOT) -> Path:
    if not (root / "frontend" / "dist" / "storyteller.stamp").is_file():
        raise Invalid("The finished interface isn't there. Start the app once with start.bat, then make the package.")
    folder = config.db_path.parent
    needed = sum(sizes(config).values()) if stories else 10**8
    if shutil.disk_usage(nearest(folder)).free < needed + 10**8:
        raise Invalid("There isn't enough room on the drive to make the package.")
    (folder / "images").mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder / "images", prefix="export-", suffix=".zip", delete=False) as out:
        made = Path(out.name)
    copy = made.with_suffix(".db")
    try:
        with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for p in app_files(root):
                z.write(p, f"{TOP}/{p.relative_to(root).as_posix()}")
            if stories:
                with closing(sqlite3.connect(config.db_path)) as here, closing(sqlite3.connect(copy)) as there:
                    here.backup(there)
                    there.execute("PRAGMA journal_mode = DELETE")
                    for table in ("settings", "story_settings"):
                        there.execute(f"DELETE FROM {table} WHERE key IN ({','.join('?' * len(PRIVATE))})", PRIVATE)  # noqa: S608  (names from this file)
                    there.commit()
                    there.execute("VACUUM")
                z.write(copy, f"{TOP}/data/{DB_NAME}")
                for name in files(folder):
                    if name.parts[0] in ("images", "voices"):
                        z.write(folder / name, f"{TOP}/data/{name.as_posix()}", zipfile.ZIP_STORED)
            else:
                values = {k: v for k, v in store.get_settings().items() if k not in PRIVATE}
                z.writestr(f"{TOP}/{SETTINGS}", json.dumps(values, ensure_ascii=False, indent=1))
        return made
    except BaseException:
        made.unlink(missing_ok=True)
        raise
    finally:
        copy.unlink(missing_ok=True)


def release_files(root: Path) -> list[Path]:
    """What a clean copy of the app needs to run: the finished page instead of what it is made from, and a README of its own."""
    page = root / "frontend" / "dist"
    return [p for p in app_files(root) if p.name != "README.md" or p.parent != root if not p.is_relative_to(root / "frontend") or p.is_relative_to(page)]


def this_pc(store, root: Path = ROOT) -> None:
    """The clean app knows no folders. On a PC that has a file with some, they are kept as settings, where nothing else was chosen."""
    try:
        said = json.loads((root / THIS_PC).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    saved = store.get_settings()
    if new := {k: v for k, v in (said.items() if isinstance(said, dict) else ()) if k in PRIVATE and k.endswith("_folder") and k not in saved and isinstance(v, str) and Path(v).is_dir()}:
        store.change_settings(new)


def take_over(store, root: Path = ROOT) -> None:
    """On the new computer, at the first start: the settings that came with the package."""
    from .settings import BY_KEY
    file = root / SETTINGS
    if not file.is_file():
        return
    if not store.get_settings():
        try:
            values = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            values = {}
        good = {}
        for key, value in values.items() if isinstance(values, dict) else ():
            if key in BY_KEY and key not in PRIVATE:
                try:
                    good[key] = BY_KEY[key].check(value)
                except ValueError:
                    continue
        store.change_settings(good)
    file.replace(file.with_name(SETTINGS + ".used"))
