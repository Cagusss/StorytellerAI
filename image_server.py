"""Starts a second, private copy of Forge Neo. By default it makes images on the processor and in RAM.

It shares the models of the installed Forge Neo but keeps its own settings in data/forge, never installs or downloads anything, and only accepts connections from this PC.
Standard library only, so any Python can run it.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "forge"
DEFAULT_PORT = 7861


# "cpu" never touches the graphics card. "shared" keeps the models in RAM and streams them to the card.
MODE_FLAGS = {"cpu": ["--cpu"], "shared": ["--lowvram"], "turns": []}


def python_of(forge: Path) -> Path:
    """A normal Forge has a virtual environment. One from the app's Install page has a Python of its own, because that can be moved."""
    usual, own = forge / "venv" / "Scripts" / "python.exe", forge / "python" / "python.exe"
    return own if own.is_file() and not usual.is_file() else usual


def command(forge: Path, port: int, checkpoint_dirs: list[str], mode: str, data: Path = DATA, models: Path | None = None) -> list[str]:
    args = [
        str(python_of(forge)), "launch.py",
        *MODE_FLAGS[mode], "--api", "--nowebui", "--port", str(port),
        # Without a server name, Forge's API-only mode listens on the whole network.
        "--server-name", "127.0.0.1",
        "--skip-prepare-environment", "--skip-install", "--skip-python-version-check",
        "--skip-torch-cuda-test", "--skip-version-check", "--no-prompt-history",
        "--data-dir", str(data), "--model-ref", str(forge / "models"),
    ]
    for folder in checkpoint_dirs:
        args += ["--ckpt-dirs", folder]
    for option, name in (("--ckpt-dirs", "diffusion_models"), ("--lora-dirs", "loras"), ("--vae-dirs", "vae"), ("--text-encoder-dirs", "text_encoders")):
        if models and (models / name).is_dir():
            args += [option, str(models / name)]
    return args


def environment(threads: int, mode: str) -> dict[str, str]:
    return {
        **os.environ,
        **({"CUDA_VISIBLE_DEVICES": "-1"} if mode == "cpu" else {}),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_PYTHON_REFRESH": "quiet",  # Forge asks for git, but doesn't need it to draw
        "OMP_NUM_THREADS": str(threads),
        "MKL_NUM_THREADS": str(threads),
    }


# Forge looks for add-ons in its data folder only, so this copy doesn't see those of the installed Forge. The one the app itself uses is copied over:
# a link would let whoever deletes or moves the app's data reach the original.
ADD_ONS = ("Krea 2 Edit V2",)
STAMP = "copied-by-storyteller.json"


def bring_add_ons(forge: Path, data: Path) -> None:
    """Copies the add-ons the app uses from the installed Forge, again when they changed there. Only reads there, and leaves alone what this app didn't copy."""
    source, target = forge / "extensions", data / "extensions"
    found = {}
    for script in sorted(source.glob("*/scripts/*.py")):
        try:
            if any(f'"{name}"' in script.read_text(encoding="utf-8", errors="ignore") for name in ADD_ONS):
                found[script.parents[1].name] = script.parents[1]
        except OSError:
            continue
    for old in target.glob(f"*/{STAMP}"):  # taken out of the installed Forge
        if old.parent.name not in found:
            shutil.rmtree(old.parent)
    for name, folder in found.items():
        # The code and its licence, not its history and tests.
        files = sorted(f for f in folder.rglob("*") if f.is_file() and not any(p.startswith(".") or p in ("tests", "__pycache__") for p in f.relative_to(folder).parts))
        state = json.dumps([[f.relative_to(folder).as_posix(), f.stat().st_size, f.stat().st_mtime_ns] for f in files])
        copy = target / name
        if (copy / STAMP).is_file():
            if (copy / STAMP).read_text(encoding="utf-8") == state:
                continue
            shutil.rmtree(copy)
        elif copy.exists():
            continue
        for f in files:
            to = copy / f.relative_to(folder)
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, to)
        (copy / STAMP).write_text(state, encoding="utf-8")


def start(forge: str, port: int, threads: int, checkpoint_dirs: list[str], mode: str = "cpu", output=None, data: Path = DATA, models: Path | None = None) -> subprocess.Popen:
    folder = Path(forge)
    if not (folder / "launch.py").is_file() or not python_of(folder).is_file():
        raise FileNotFoundError(f"Forge Neo was not found in {folder}.")
    data.mkdir(parents=True, exist_ok=True)
    try:
        bring_add_ons(folder, data)
    except OSError as exc:  # pictures work without them
        print(f"The add-ons of the installed Forge couldn't be copied: {exc}", file=sys.stderr)
    return subprocess.Popen(
        command(folder, port, checkpoint_dirs, mode, data, models),
        cwd=folder,
        env=environment(threads, mode),
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT if output else None,
        # Below normal priority: the story and the desktop come first.
        creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
    )


def saved(setting: str) -> str:
    """A folder from the app's settings, for when this file is started by itself."""
    try:
        data = Path(json.loads((ROOT / "storage.json").read_text(encoding="utf-8-sig"))["folder"])
    except (OSError, ValueError, KeyError, TypeError):
        data = ROOT / "data"
    try:
        db = sqlite3.connect(f"{(data / 'stories.db').resolve().as_uri()}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM settings WHERE key = ?", (setting,)).fetchone()
        finally:
            db.close()
        found = json.loads(row[0]) if row else ""
    except (sqlite3.Error, ValueError):
        return ""
    if not isinstance(found, str):
        return ""
    return str(Path(found.replace("{data}", str(data), 1))) if found.startswith("{data}") else found


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forge", default=saved("images.forge_folder"), help="usually the folder from the app's settings")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--ckpt-dirs", nargs="*", default=[f] if (f := saved("images.extra_model_folder")) else [])
    parser.add_argument("--mode", choices=list(MODE_FLAGS), default="cpu")
    options = parser.parse_args()
    if not options.forge:
        sys.exit("No folder of Forge Neo is known yet. Get it in the app under Settings, Install, or give its folder under Settings, Images.")
    try:
        process = start(options.forge, options.port, options.threads, options.ckpt_dirs, options.mode)
    except FileNotFoundError as exc:
        sys.exit(str(exc))
    try:
        sys.exit(process.wait())
    except KeyboardInterrupt:
        process.wait()
