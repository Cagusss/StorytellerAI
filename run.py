"""Sets the app up on first run, then starts it and opens the browser. Uses only the standard library."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
FRONTEND = ROOT / "frontend"
DIST = FRONTEND / "dist"
PORT = int(os.environ.get("STORYTELLER_PORT", "8765"))
URL = f"http://127.0.0.1:{PORT}"
AGAIN = 75  # the server ends with this when it is to start again, see backend/app/power.py


def digest(paths) -> str:
    h = hashlib.sha256()
    for path in sorted(paths):
        h.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def is_current(stamp: Path, value: str) -> bool:
    return stamp.is_file() and stamp.read_text() == value


def data_folder() -> Path:
    try:
        return Path(json.loads((ROOT / "storage.json").read_text(encoding="utf-8-sig"))["folder"])
    except (OSError, ValueError, KeyError, TypeError):
        return ROOT / "data"


def its_python_is_gone() -> bool:
    """A virtual environment only works while the Python it was made with is still in its place."""
    try:
        said = (VENV / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return True
    home = next((line.partition("=")[2].strip() for line in said.splitlines() if line.partition("=")[0].strip() == "home"), "")
    return not Path(home).is_dir()


def portable_npm() -> str | None:
    """Node.js in the app's own folder. Asks before it gets it."""
    folder = data_folder() / "tools" / "node"
    if (folder / "npm.cmd").is_file():
        return str(folder / "npm.cmd")
    if os.name != "nt" or not sys.stdin.isatty():
        return None
    parts = json.loads((ROOT / "backend" / "app" / "install-list.json").read_text(encoding="utf-8"))["components"]
    node = next(p for p in parts if p["id"] == "node")
    if input(f"Node.js is needed to build the interface. Download a private copy ({node['bytes'] / 1e6:.0f} MB) into {folder}? Y/N ").strip().lower() not in ("y", "yes"):
        return None
    get_node(node, folder)
    return str(folder / "npm.cmd")


def get_node(node: dict, folder: Path) -> None:
    folder.parent.mkdir(parents=True, exist_ok=True)
    archive, new = folder.with_name("node.zip"), folder.with_name("node.new")
    print("Downloading Node.js...")
    try:
        with urllib.request.urlopen(node["url"], timeout=60) as here, open(archive, "wb") as there:
            shutil.copyfileobj(here, there)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != node["sha256"]:
            sys.exit("The download of Node.js is damaged. Run this again.")
        shutil.rmtree(new, ignore_errors=True)
        shutil.unpack_archive(archive, new)
        os.replace(next(new.iterdir()), folder)
    except OSError as exc:
        sys.exit(f"Node.js couldn't be downloaded: {exc}")
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(new, ignore_errors=True)


def ensure_python() -> None:
    requirements = ROOT / "backend" / "requirements.txt"
    stamp, value = VENV / "storyteller.stamp", digest([requirements])
    gone = its_python_is_gone()
    if PYTHON.is_file() and is_current(stamp, value) and not gone:
        return
    print("Setting up Python packages (first run only)...")
    if not PYTHON.is_file() or gone:
        subprocess.run([sys.executable, "-m", "venv", "--clear", str(VENV)], check=True)
    subprocess.run(
        [str(PYTHON), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(requirements)],
        check=True,
    )
    stamp.write_text(value)


def ensure_frontend() -> None:
    if (DIST / "index.html").is_file() and not (FRONTEND / "src").is_dir():
        return  # a finished app, without what the page is made from
    sources = [p for p in (FRONTEND / "src").rglob("*") if p.is_file()]
    sources += [FRONTEND / n for n in ("index.html", "package.json", "package-lock.json", "vite.config.ts", "tsconfig.json")]
    stamp, value = DIST / "storyteller.stamp", digest(sources)
    if is_current(stamp, value):
        return
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm") or portable_npm()
    if not npm:
        sys.exit("Node.js is needed to build the interface the first time. Install it from https://nodejs.org and run this again.")
    print("Building the interface...")
    os.environ["PATH"] = str(Path(npm).parent) + os.pathsep + os.environ["PATH"]  # npm starts node by its name
    # Installed again when an update changes the packages. Folders from before this stamp are taken as they are.
    modules, packages = FRONTEND / "node_modules", digest([FRONTEND / "package-lock.json"])
    installed = modules / "storyteller.stamp"
    if not (modules / ".package-lock.json").is_file() or (installed.is_file() and not is_current(installed, packages)):
        subprocess.run([npm, "ci", "--prefer-offline", "--no-fund", "--no-audit"], cwd=FRONTEND, check=True)
    installed.write_text(packages)
    subprocess.run([npm, "run", "build"], cwd=FRONTEND, check=True)
    stamp.write_text(value)


def is_up() -> bool:
    try:
        with urllib.request.urlopen(URL + "/api/health", timeout=1) as response:
            return json.load(response).get("app") == "storyteller"
    except (OSError, ValueError):
        return False


def open_when_ready() -> None:
    for _ in range(60):
        if is_up():
            webbrowser.open(URL)
            return
        time.sleep(0.5)


def main() -> int:
    if sys.version_info < (3, 11):
        sys.exit("Python 3.11 or newer is needed.")
    show = "--no-browser" not in sys.argv
    if is_up():
        print(f"StorytellerAI is already running at {URL}")
        if show:
            webbrowser.open(URL)
        return 0
    ensure_python()
    ensure_frontend()
    if show:
        threading.Thread(target=open_when_ready, daemon=True).start()
    print(f"\nStorytellerAI: {URL}\nKeep this window open while you play. Press Ctrl+C to quit.\n")
    try:
        return subprocess.run(
            [str(PYTHON), "-m", "app.serve", "--port", str(PORT)], cwd=ROOT / "backend",
        ).returncode
    except KeyboardInterrupt:
        return 0


def start() -> int:
    """Restart, in the app, starts this file anew, so that an update of it counts too. The page is open already."""
    code = main()
    while code == AGAIN and "--again" not in sys.argv:
        print("\nStarting again...")
        try:
            code = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--no-browser", "--again"]).returncode
        except KeyboardInterrupt:
            return 0
    return code


if __name__ == "__main__":
    try:
        sys.exit(start())
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Setup failed: {exc}")
