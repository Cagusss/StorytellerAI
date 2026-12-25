"""Finds the largest context with which a model still runs wholly on the graphics card, and about as fast as with a small one.

It loads the model once for each size, so it only runs when the player asks, and never beside a reply or a picture."""
import asyncio
import logging
import subprocess

from .llm import ChatRequest, LLMError, ModelInfo

log = logging.getLogger(__name__)

SIZES = (8192, 12288, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144)
SPARE = 1_000_000_000  # bytes that stay free on the card, for Windows and the browser
AS_FAST = 0.85  # of the speed with the smallest size


def free_on_card() -> int | None:
    """Free bytes on the graphics card with the most of them, or None when nvidia-smi can't tell."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return max(int(x) for x in out.stdout.split()) * 1024 * 1024 if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class Fit:
    def __init__(self, roles, client, idle, free=free_on_card):
        """`idle()`: may the graphics card be used for this now?"""
        self.roles, self.client, self.idle, self.free = roles, client, idle, free
        self.job: dict | None = None
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return bool(self._task) and not self._task.done()

    def start(self, info: ModelInfo) -> dict:
        self.job = {"model": info.name, "trying": 0, "best": 0, "why": "", "error": "", "over": False}
        self._task = asyncio.create_task(self._run(info, self.job))
        return self.job

    async def stop(self) -> None:
        if self.running:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self, info: ModelInfo, job: dict) -> None:
        try:
            most = info.context_length or SIZES[-1]
            first = 0.0
            for size in [*(s for s in SIZES if s < most), *([most] if most <= SIZES[-1] else [])]:
                if not self.idle():
                    raise LLMError("It stopped, because the graphics card was needed for the story or a picture. Try again when it is quiet.")
                job["trying"] = size
                why, speed = await self._try(info, size, first)
                if why:
                    job["why"] = why
                    break
                first, job["best"] = first or speed, size
            else:
                job["why"] = "That is the most this model can read."
            if not job["best"]:
                raise LLMError(f"Nothing was changed, because even the smallest size doesn't work. {job['why']}")
            profile = self.roles.profile(info)
            self.roles.store.save_profile(info.name, profile=profile.model_copy(update={"auto_ctx": True, "best_ctx": job["best"], "num_ctx": job["best"]}).model_dump())
        except asyncio.CancelledError:
            job["error"] = "Stopped. Nothing was changed."
        except LLMError as exc:
            job["error"] = str(exc)
        except Exception:
            log.exception("Finding the best context size failed")
            job["error"] = "Something went wrong. Nothing was changed."
        finally:
            job["over"] = True

    async def _try(self, info: ModelInfo, size: int, first: float) -> tuple[str, float]:
        """(what speaks against this size, tokens per second)"""
        profile, speed = self.roles.profile(info), 0.0
        request = ChatRequest(info.name, [{"role": "user", "content": "Describe a lighthouse at dawn in detail."}], 120,
                              {**profile.options(), "num_ctx": size}, False, profile.keep_alive, purpose="size")
        try:
            async for chunk in self.client.chat(request):
                if chunk.done:
                    speed = chunk.stats.get("tokens_per_second") or 0.0
        except LLMError as exc:
            if exc.code != "llm_error":
                raise  # Ollama is closed or the model is gone, which says nothing about the size
            return f"With {size:,} tokens Ollama couldn't load the model.", 0
        whole, on_card = await self.client.placement(info.name)
        if not whole:
            raise LLMError("Ollama doesn't tell where the model is loaded, so the best size can't be found. Set a fixed size.")
        if on_card < whole:
            return f"With {size:,} tokens the model no longer fits wholly on the graphics card.", speed
        free = await asyncio.to_thread(self.free)
        if free is not None and free < SPARE:
            return f"With {size:,} tokens the graphics card is almost full.", speed
        if first and speed < first * AS_FAST:
            return f"With {size:,} tokens the model writes clearly slower.", speed
        return "", speed
