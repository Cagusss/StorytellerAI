"""Downloads one part, checks it, unpacks it and puts it in its place. Everything here runs in a thread of its own."""
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import zipfile
import zlib
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urljoin, urlsplit

import httpx

from .parts import HOSTS, Places, long, patient

WAITS = (3, 15, 60)  # seconds before each new try
BLOCK = 1 << 20
AGENT = {"User-Agent": "StorytellerAI", "Accept-Encoding": "identity"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Stopped(Exception):
    pass


class Failed(Exception):
    """Worth showing as written. Trying again by itself wouldn't help."""


class Refused(Failed):
    """The page wants an account, or terms to be accepted."""


class Work:
    """What a job tells the screen, and how it is told to stop."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.state, self.done, self.total, self.detail = "waiting", 0, 0, ""
        self._mark, self._speed = (time.monotonic(), 0), 0.0

    def begin(self, state: str, total: int = 0, done: int = 0) -> None:
        self.state, self.total, self.done, self.detail = state, total, done, ""
        self._mark, self._speed = (time.monotonic(), done), 0.0

    def step(self, more: int = 0) -> None:
        if self.stop.is_set():
            raise Stopped
        self.done += more
        since = time.monotonic() - self._mark[0]
        if since >= 2:
            now = (self.done - self._mark[1]) / since
            self._speed = now if not self._speed else 0.7 * self._speed + 0.3 * now
            self._mark = (time.monotonic(), self.done)

    def view(self) -> dict:
        left = round((self.total - self.done) / self._speed) if self._speed > 0 and self.total else None
        return {"state": self.state, "done": self.done, "total": self.total, "left": left, "detail": self.detail}


def may_go(source: str, url: str) -> bool:
    """May a download from `source` be sent on to this address?"""
    at = urlsplit(url)
    host = (at.hostname or "").lower()
    allowed = HOSTS.get(source, (source,))
    return at.scheme == "https" and not at.username and at.port in (None, 443) and any(host == a or a.startswith(".") and host.endswith(a) for a in allowed)


def part_file(places: Places, part: dict) -> Path:
    """The unfinished file. Its name follows the address, so that another version never goes on with it."""
    return places.data / "downloads" / f"{part['id']}-{zlib.crc32(part['url'].encode()):08x}.part"


def checksum(path: Path, work: Work) -> str:
    h = hashlib.sha256()
    with open(long(path), "rb") as f:
        while block := f.read(BLOCK):
            work.step(len(block))
            h.update(block)
    return h.hexdigest()


# --- the download ---

def _open(client: httpx.Client, method: str, url: str, headers: dict) -> httpx.Response:
    """Follows a redirect only to where the source is known to keep its files."""
    source = urlsplit(url).hostname
    for _ in range(6):
        response = client.send(client.build_request(method, url, headers={**AGENT, **headers}), stream=True)
        if response.status_code not in (301, 302, 303, 307, 308):
            return response
        response.close()
        url = urljoin(url, response.headers.get("location", ""))
        if not may_go(source, url):
            raise Failed(f"{source} sent the download on to {urlsplit(url).hostname or 'nowhere'}, which the app doesn't know. Nothing was taken from there")
    raise Failed("The address leads in a circle")


def _refuse(response: httpx.Response) -> None:
    code = response.status_code
    if code in (401, 403):
        raise Refused("The page wants an account, or its terms accepted. Open it, download the file there, then choose it here")
    if code in (404, 410):
        raise Failed("The file isn't there any more. Use the update prompt to find its new address")
    if code == 429 or code >= 500:
        raise httpx.HTTPError(f"the server answered {code}")
    if code not in (200, 206):
        raise Failed(f"The server answered {code}")


def from_source(client: httpx.Client, part: dict) -> str | None:
    """The checksum the source itself gives, for a list without one."""
    url = part["url"]
    host = urlsplit(url).hostname
    if host == "huggingface.co":
        response = client.request("HEAD", url, headers=AGENT)
        if response.status_code in (401, 403):
            _refuse(response)
        if response.status_code >= 500:
            raise httpx.HTTPError(f"the server answered {response.status_code}")
        tag = response.headers.get("x-linked-etag", "").removeprefix("W/").strip('"').lower()
        return tag if re.fullmatch(r"[0-9a-f]{64}", tag) else None
    if host == "github.com" and (m := re.fullmatch(r"/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/]+)", urlsplit(url).path)):
        response = client.get(f"https://api.github.com/repos/{m[1]}/{m[2]}/releases/tags/{quote(m[3], safe='%')}", headers=AGENT)
        if response.is_success:
            digest = next((a.get("digest") or "" for a in response.json().get("assets") or [] if a.get("name") == m[4]), "")
            if re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                return digest[7:]
    return None


def download(client: httpx.Client, part: dict, file: Path, work: Work) -> None:
    """Until the file is as long as it should be. Goes on where it was stopped."""
    size = part["bytes"]
    file.parent.mkdir(parents=True, exist_ok=True)
    tries = 0
    while True:
        have = file.stat().st_size if file.exists() else 0
        if have > size:
            remove(file)
            have = 0
        work.begin("downloading", size, have)
        work.step()
        if have == size:
            return
        try:
            response = _open(client, "GET", part["url"], {"Range": f"bytes={have}-"} if have else {})
            try:
                if response.status_code == 416:
                    remove(file)
                    raise httpx.HTTPError("the unfinished file didn't fit")
                _refuse(response)
                again = response.status_code == 206
                if again and not response.headers.get("content-range", "").startswith(f"bytes {have}-"):
                    raise Failed("The server sent another part of the file than asked")
                if not again:
                    work.begin("downloading", size)
                    have = 0
                told = response.headers.get("content-length")
                if told and told.isdigit() and have + int(told) != size:
                    raise Failed(f"The file there has another size than the list says ({have + int(told):,} instead of {size:,} bytes), so it is another file now")
                with patient(lambda: open(file, "ab" if again else "wb")) as out:
                    for block in response.iter_bytes():  # as it comes, so that a break or a pause loses nothing
                        work.step(len(block))
                        if work.done > size:
                            raise Failed("The file there is larger than the list says")
                        out.write(block)
                        tries = 0
            finally:
                response.close()
            if file.stat().st_size < size:
                raise httpx.HTTPError("the connection ended early")
        except Failed:
            raise
        except httpx.HTTPError as exc:
            if tries >= len(WAITS):
                raise Failed(f"The download broke off {tries + 1} times ({exc or type(exc).__name__}). “Try again” goes on from here") from exc
            work.detail = "The connection broke. Trying again soon."
            if work.stop.wait(WAITS[tries]):
                raise Stopped from exc
            tries += 1


def verify(client: httpx.Client | None, part: dict, file: Path, work: Work) -> tuple[str, str]:
    """(checksum, where the right one came from: list, source or size). A wrong file is deleted, never used."""
    right, by = part.get("sha256"), "list"
    if not right and client:
        for wait in (*WAITS, None):
            try:
                right, by = from_source(client, part), "source"
                break
            except httpx.HTTPError as exc:
                if wait is None:
                    raise Failed("The source couldn't be asked for the checksum") from exc
                if work.stop.wait(wait):
                    raise Stopped from exc
    work.begin("checking", part["bytes"])
    if file.stat().st_size != part["bytes"]:
        remove(file)
        raise Failed("The file has the wrong size, so it was deleted")
    got = checksum(file, work)
    if right and got != right:
        remove(file)
        raise Failed("The file isn't the one the list means: its checksum is wrong. It was deleted")
    return got, by if right else "size"


# --- unpacking ---

def _safe(name: str) -> str:
    """The name of something in an archive, if it stays inside."""
    clean = name.replace("\\", "/")
    if clean.startswith("/") or re.match(r"[A-Za-z]:", clean) or ".." in clean.split("/") or "\0" in clean or ":" in clean:
        raise Failed("Something in the archive would be written outside its folder, so nothing was unpacked")
    return clean


def unpack(kind: str, archive: Path, into: Path, work: Work, seven: Path | None = None) -> None:
    remove(into)
    os.makedirs(long(into))
    try:
        if kind == "zip":
            with zipfile.ZipFile(archive) as z:
                names = z.infolist()
                for e in names:
                    _safe(e.filename)
                work.begin("unpacking", sum(e.file_size for e in names))
                for e in names:
                    target = os.path.join(long(into), *_safe(e.filename).strip("/").split("/"))
                    if e.is_dir():
                        os.makedirs(target, exist_ok=True)
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with z.open(e) as a, open(target, "wb") as b:
                        while block := a.read(BLOCK):
                            work.step(len(block))
                            b.write(block)
        elif kind == "tar.gz":
            work.begin("unpacking", archive.stat().st_size)
            with open(archive, "rb") as raw, tarfile.open(fileobj=raw, mode="r:gz") as t:
                for e in t:
                    _safe(e.name)
                    work.step(raw.tell() - work.done)
                    t.extract(e, long(into), filter="data")
        else:
            if not seven or not seven.is_file():
                raise Failed("7-Zip is missing, which unpacks this")
            _listed(seven, archive)
            work.begin("unpacking")
            run([str(seven), "x", "-y", "-bso0", "-bsp0", f"-o{into}", str(archive)], work, "Unpacking failed")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError, zlib.error) as exc:
        raise Failed("The archive is damaged") from exc


def _listed(seven: Path, archive: Path) -> None:
    out = subprocess.run([str(seven), "l", "-slt", "-ba", "-sccUTF-8", str(archive)], capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=600)
    if out.returncode:
        raise Failed("The archive is damaged")
    for line in out.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("Path = "):
            _safe(line[7:])
        elif re.match(r"(Symbolic Link|Hard Link|Link) = .", line):
            raise Failed("The archive holds links to other places, so nothing was unpacked")


def run(args: list[str], work: Work, failed: str, env: dict | None = None, cwd: Path | None = None) -> None:
    """A program of the app's own, whose last line is shown while it works."""
    lines: list[str] = []
    process = subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)

    def read() -> None:
        for raw in process.stdout:
            if line := raw.decode("utf-8", "replace").strip():
                lines.append(line[:300])
                del lines[:-30]
                work.detail = line[:120]
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    while process.poll() is None:
        if work.stop.wait(0.2):
            end_tree(process)
            raise Stopped
    reader.join(5)
    if process.returncode:
        raise Failed(f"{failed}: {' '.join(lines[-4:])[-600:] or f'it ended with {process.returncode}'}")


def end_tree(process: subprocess.Popen) -> None:
    """A program and all it started."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    else:
        process.kill()
    process.wait(30)


# --- into its place ---

def remove(path: Path) -> None:
    """Only ever called for paths in the app's own folders."""
    where = long(path)
    if os.path.islink(where) or os.path.isjunction(where):
        os.rmdir(where)
    elif os.path.isdir(where):
        def writable(function, name, _):
            os.chmod(name, 0o700)
            function(name)
        shutil.rmtree(where, onexc=writable)
    elif os.path.exists(where):
        patient(lambda: os.remove(where))


def rename(a: Path, b: Path) -> None:
    """A virus scanner may still be reading what was just written, and that can be a lot."""
    patient(lambda: os.rename(long(a), long(b)), (0.2, 0.5, 1, 2, 4))


def aside(path: Path) -> Path:
    return path.with_name(path.name + ".old")


def place(new: Path, target: Path) -> Path | None:
    """Puts the new version where the old one was, which stays beside it. If that fails, the old one is back."""
    os.makedirs(long(target.parent), exist_ok=True)
    old = None
    if os.path.exists(long(target)):
        old = aside(target)
        remove(old)
        rename(target, old)
    try:
        rename(new, target)
    except OSError:
        if old:
            rename(old, target)
        raise
    return old


def swap(target: Path) -> None:
    """The old version and the new one change places."""
    old, between = aside(target), target.with_name(target.name + ".between")
    remove(between)
    rename(target, between)
    try:
        rename(old, target)
    except OSError:
        rename(between, target)
        raise
    rename(between, old)


def only_folder(into: Path) -> Path:
    """Archives often hold everything in one folder."""
    inside = os.listdir(long(into))
    return into / inside[0] if len(inside) == 1 and os.path.isdir(long(into / inside[0])) else into


# --- Forge Neo's Python packages ---

PACKAGE = re.compile(r"[A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+")


def forge_needs(folder: Path) -> tuple[list[str], str, list[str]]:
    """What this version of Forge would install by itself: PyTorch, where that comes from, and the rest."""
    try:
        text = (folder / "modules" / "launch_utils.py").read_text(encoding="utf-8")
    except OSError as exc:
        raise Failed("This version of Forge Neo is built differently, so the app can't install its packages") from exc

    def said(name: str) -> str:
        m = re.search(rf'os\.environ\.get\("{name}", f?"([^"]*)"\)', text)
        return m[1] if m else ""
    torch, index = PACKAGE.findall(said("TORCH_COMMAND")), said("TORCH_INDEX_URL")
    more = [p for name in ("PACKAGING_PACKAGE", "GRADIO_PACKAGE") for p in PACKAGE.findall(said(name))]
    if not any(t.startswith("torch==") for t in torch) or urlsplit(index).scheme != "https" or urlsplit(index).hostname != "download.pytorch.org" or not (folder / "requirements.txt").is_file():
        raise Failed("This version of Forge Neo is built differently, so the app can't install its packages")
    return torch, index, more


def caches(tools: Path) -> dict[str, str]:
    """Nothing is left in the user's own folders."""
    at = tools / "cache"
    return {"UV_CACHE_DIR": str(at / "uv"), "PIP_CACHE_DIR": str(at / "pip"), "HF_HOME": str(at / "huggingface"), "TORCH_HOME": str(at / "torch")}


def forge_packages(folder: Path, tools: Path, work: Work) -> None:
    """A Python of its own inside Forge's folder: a virtual environment couldn't be moved."""
    python, uv = tools / "python", tools / "uv" / "uv.exe"
    if not (python / "python.exe").is_file() or not uv.is_file():
        raise Failed("The app's own Python or uv is missing")
    torch, index, more = forge_needs(folder)
    work.begin("packages")
    shutil.copytree(long(python), long(folder / "python"), dirs_exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("UV_", "PIP_", "PYTHON", "VIRTUAL_ENV", "CONDA"))}
    env |= {**caches(tools), "UV_NO_CONFIG": "1", "UV_PYTHON_DOWNLOADS": "never"}
    install = [str(uv), "pip", "install", "--python", str(folder / "python" / "python.exe"), "--break-system-packages", "--no-progress"]
    run([*install, *torch, "--extra-index-url", index, "--index-strategy", "unsafe-best-match"], work, "PyTorch couldn't be installed", env)
    run([*install, *more, "-r", str(folder / "requirements.txt")], work, "The packages of Forge Neo couldn't be installed", env)
    remove(tools / "cache" / "uv")


def comfy_models(folder: Path, models: Path) -> None:
    """Tells ComfyUI where the shared models are. Written anew at every start, so a moved folder is no problem."""
    lines = ["# Written by StorytellerAI", "storyteller:", f"    base_path: {models.as_posix()}"]
    lines += [f"    {n}: {n}" for n in ("diffusion_models", "text_encoders", "vae", "loras", "frame_interpolation")]
    (folder / "ComfyUI" / "extra_model_paths.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


