"""Closing the app, starting it again, and giving the memory of the models back. Only the app's own page may ask for it."""
import asyncio
import logging
import re
import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Literal

from .images import ImageError
from .llm import LLMError
from .store import Invalid

log = logging.getLogger("storyteller.power")

CLOSED, AGAIN = 0, 75  # how the server ends; run.py starts everything again after AGAIN


class Leave(BaseModel):
    how: Literal["exit", "restart"]
    stop: bool = False  # also when something is being made


class Unload(BaseModel):
    stop: bool = False


class Pages(StaticFiles):
    """The built interface. Its files have a hash in their names; the page that names them is always asked for anew, or an update would go unseen."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        kept = "/assets/" in str(args[0]).replace("\\", "/")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if kept else "no-cache"
        return response


class Awake:
    """After "Unload models" nothing loads one by itself until the player does something again."""

    def __init__(self, app, cards, queue):
        self.app, self.cards, self.queue = app, cards, queue

    async def __call__(self, scope, receive, send):
        if self.cards.resting and scope["type"] == "http" and scope["method"] != "GET" and not scope["path"].startswith(("/api/app/", "/api/settings")):
            self.cards.resting = False
            self.queue.wake()
        await self.app(scope, receive, send)


def built(dist: Path) -> list[str]:
    """The names of the files the newest page is made of. A page that has others is an old one."""
    try:
        return sorted(re.findall(r"assets/[\w.-]+\.(?:js|css)", (dist / "index.html").read_text(encoding="utf-8")))
    except OSError:
        return []


def own_page(request: Request) -> None:
    """A page of another website can send a request here, but not with this header, and not as this origin."""
    origin = request.headers.get("origin")
    if request.headers.get("x-storyteller") != "1" or origin and origin != f"http://{request.headers.get('host')}":
        raise Invalid("Only the app's own page can do that.")


def making(generator, queue) -> list[str]:
    out = ["a reply"] if generator.running else []
    if image := queue.making():
        out.append("a video" if image["media"] == "video" else "a picture")
    return out


def add_power(app: FastAPI, store, roles, llm, cards, generator, queue, videos, dist: Path) -> None:
    app.state.generator = generator
    app.state.leave = None  # set by serve.py: ends the server with a code
    app.state.boot = uuid.uuid4().hex
    app.add_middleware(Awake, cards=cards, queue=queue)

    def in_the_way(stop: bool, installing: bool = False) -> JSONResponse | None:
        found = making(generator, queue)
        if installing and app.state.installer.active:
            found.append("an installation")
        return JSONResponse({"code": "making", "making": found, "detail": f"The app is making {' and '.join(found)}."}, status_code=409) if found and not stop else None

    @app.get("/api/health")
    async def health():
        return {"app": "storyteller", "boot": app.state.boot, "built": built(dist)}

    @app.post("/api/app/leave")
    async def leave(body: Leave, request: Request):
        own_page(request)
        if not app.state.leave:
            raise Invalid("The app wasn't started with start.bat, so it can't close itself. Close it where you started it.")
        if refused := in_the_way(body.stop, installing=True):
            return refused
        # What is stopped is saved as far as it got, when the server ends. First, this answer has to arrive.
        asyncio.get_running_loop().call_later(0.3, app.state.leave, AGAIN if body.how == "restart" else CLOSED)
        return {"boot": app.state.boot}

    @app.post("/api/app/unload")
    async def unload(body: Unload, request: Request):
        """Everything the app has loaded leaves the graphics card and RAM. What other programs use stays."""
        own_page(request)
        if refused := in_the_way(body.stop):
            return refused
        cards.resting = True
        gone: list[str] = []
        kept: list[dict] = []
        if (image := queue.making()):
            await queue.cancel(image["id"])
        await generator.stop_all()
        for _ in range(100):
            if not queue.making():
                break
            await asyncio.sleep(0.1)

        async def attempt(name: str, work: Callable) -> None:
            try:
                gone.extend(await work())
            except (LLMError, ImageError, OSError) as exc:
                kept.append({"name": name, "why": str(exc)})
            except Exception as exc:
                log.exception("Unloading %s failed", name)
                kept.append({"name": name, "why": f"Something went wrong: {exc}"})

        async def story_models():
            wanted = llm.used | {v for id_ in [None, *(s["id"] for s in store.list_stories())] for k in ("models.narrator", "models.helper") if (v := roles.values(id_)[k])}
            await llm.rest()
            return await llm.unload_all(wanted)

        values = roles.values()
        # At the same time, because Windows takes seconds to say that a program isn't there.
        await asyncio.gather(attempt("Ollama", story_models), attempt("Forge Neo", lambda: queue.host.unload(values)), attempt("ComfyUI", lambda: videos.host.unload(values)), attempt("ComfyUI for voices", lambda: queue.voices.unload(values)))
        return {"gone": gone, "kept": kept}
