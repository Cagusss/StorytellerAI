"""How busy this PC is: graphics card, processor and memory. Only asks, changes nothing."""
import ctypes
import os
import subprocess
import threading
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MB = 1024 * 1024
FRESH = 1.0  # seconds for which an answer counts, when several pages ask

_lock = threading.Lock()
_last: tuple[float, dict] | None = None
_times: tuple[int, int] | None = None  # of the processor, when it was last asked: (idle, all)


def graphics() -> dict | None:
    """The card with the most memory, or None when nvidia-smi can't tell."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW)
        cards = [[x.strip() for x in line.split(",")] for line in out.stdout.splitlines() if line.count(",") == 3] if out.returncode == 0 else []
        name, load, used, total = max(cards, key=lambda c: int(c[3]))
        return {"name": name, "load": int(load), "used": int(used) * MB, "total": int(total) * MB}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def memory() -> dict | None:
    if os.name != "nt":
        return None

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), *((n, ctypes.c_ulonglong) for n in ("total", "free", "a", "b", "c", "d", "e"))]
    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return {"used": status.total - status.free, "total": status.total}


def _processor_times() -> tuple[int, int] | None:
    if os.name != "nt":
        return None
    idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    return idle.value, kernel.value + user.value  # the kernel's time has the idle time in it


def share(before: tuple[int, int] | None, now: tuple[int, int] | None) -> int | None:
    """Percent of the time between the two in which the processor worked."""
    if not before or not now or now[1] <= before[1]:
        return None
    return round(100 * (1 - (now[0] - before[0]) / (now[1] - before[1])))


def look() -> dict:
    """Takes a moment, so it runs beside the app."""
    global _last, _times
    with _lock:
        if _last and time.monotonic() - _last[0] < FRESH:
            return _last[1]
        if not _last or time.monotonic() - _last[0] > 10:  # the time since then would say little about now
            _times = _processor_times()
            time.sleep(0.2)
        now = _processor_times()
        cpu, _times = share(_times, now), now
        found = {"gpu": graphics(), "ram": memory(), "cpu": cpu}
        _last = (time.monotonic(), found)
        return found
