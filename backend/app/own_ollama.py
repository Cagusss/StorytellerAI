"""The app's own copy of Ollama, in the folder with the tools. A normal Ollama on this PC is used first and never touched."""
import asyncio
import ctypes
import logging
import os
import subprocess
import time
from pathlib import Path

import httpx

from .fetch import NO_WINDOW, caches, end_tree
from .ollama import OllamaClient
from .parts import Places

log = logging.getLogger("storyteller.ollama")

PORT = 11435  # a normal Ollama has 11434
URL = f"http://127.0.0.1:{PORT}"


def environment(places: Places) -> dict[str, str]:
    root = places.root
    home = root / "tools" / "cache" / "ollama-home"  # it keeps a key there, else in the user's own folder
    return {**{k: v for k, v in os.environ.items() if not k.upper().startswith("OLLAMA_")}, **caches(root / "tools"),
            "OLLAMA_MODELS": str(root / "models" / "ollama"), "OLLAMA_HOST": f"127.0.0.1:{PORT}", "USERPROFILE": str(home), "HOME": str(home)}


class Leash:
    """Windows ends what is on it together with the app, also when the app is closed by force."""

    def __init__(self) -> None:
        self._job = None
        if os.name != "nt":
            return

        class Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", ctypes.c_uint32), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                        ("e", ctypes.c_uint32), ("f", ctypes.c_size_t), ("g", ctypes.c_uint32), ("h", ctypes.c_uint32)]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("i", ctypes.c_size_t), ("j", ctypes.c_size_t), ("k", ctypes.c_size_t), ("l", ctypes.c_size_t)]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        job = kernel.CreateJobObjectW(None, None)
        if job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self._job, self._kernel = job, kernel

    def hold(self, process: subprocess.Popen) -> bool:
        return bool(self._job and self._kernel.AssignProcessToJobObject(self._job, int(process._handle)))


class OwnOllama:
    def __init__(self, places: Places, llm, roles, usual: str, fixed: bool):
        self.places, self.llm, self.roles = places, llm, roles
        self.usual, self.fixed = usual, fixed or not isinstance(llm, OllamaClient)
        self._process: subprocess.Popen | None = None
        self._leash: Leash | None = None
        self._lock = asyncio.Lock()
        self.problem = ""

    def program(self) -> Path | None:
        exe = self.places.root / "tools" / "ollama" / "ollama.exe"
        return exe if exe.is_file() else None

    @property
    def used(self) -> bool:
        return self.llm.base_url == URL if isinstance(self.llm, OllamaClient) else False

    @staticmethod
    async def answers(url: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5, connect=1.5), trust_env=False) as http:
                return (await http.get(url + "/api/version")).is_success
        except httpx.HTTPError:
            return False

    async def settle(self) -> None:
        """Chooses which Ollama the app talks to, and starts the own one if it is that."""
        if self.fixed or not self.program() and not self.used:
            return
        async with self._lock:
            wanted = self.roles.values()["models.ollama"]
            own = bool(self.program()) and (wanted == "own" or wanted == "auto" and (self.used and await self.answers(URL) or not await self.answers(self.usual)))
            if own and await self._start():
                self.llm.point(URL)
            else:
                self.llm.point(self.usual)
                if not own:
                    await self.stop()

    async def _start(self) -> bool:
        self.problem = ""
        if await self.answers(URL):
            return True
        if self._process is None or self._process.poll() is not None:
            exe, env = self.program(), environment(self.places)
            for name in ("OLLAMA_MODELS", "USERPROFILE"):
                Path(env[name]).mkdir(parents=True, exist_ok=True)
            self.places.work.mkdir(parents=True, exist_ok=True)
            try:
                with open(self.places.work / "ollama.log", "wb") as output:
                    self._process = subprocess.Popen([str(exe), "serve"], cwd=exe.parent, env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
            except OSError as exc:
                self.problem = f"The app's own Ollama can't be started: {exc}"
                return False
            self._leash = self._leash or Leash()
            self._leash.hold(self._process)
        deadline = time.monotonic() + 60
        while not await self.answers(URL):
            if self._process.poll() is not None or time.monotonic() > deadline:
                self.problem = f"The app's own Ollama didn't start. Details are in {self.places.work / 'ollama.log'}."
                log.warning(self.problem)
                return False
            await asyncio.sleep(0.3)
        return True

    async def stop(self) -> None:
        """Ends only the copy this app started, with the model it has loaded."""
        process, self._process = self._process, None
        if process and process.poll() is None:
            await asyncio.to_thread(end_tree, process)
