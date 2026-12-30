"""Ollama implementation of LLMClient. It gets or deletes a model only for the Install page, when the player asks for that."""
import asyncio
import json
import os
import re
import time
from contextlib import aclosing
from typing import AsyncIterator, Callable

import httpx

from . import calls
from .card import Card
from .llm import ChatRequest, Chunk, LLMError, LLMUnavailable, ModelInfo, ModelMissing

DOWN = (
    "Can't reach Ollama at {url}. Open the Ollama app from the Start menu, "
    "wait a few seconds, then try again."
)
OWN_DOWN = "The app's own Ollama doesn't answer. Restart the app with the arrow beside Exit, then try again."
MISSING = 'The model "{name}" is not installed in Ollama. Pick another model in the settings.'

UNLOAD_WAIT = 60  # seconds
NOT_WITHOUT = re.compile(r"\bthink|\bpeg\b|expected .*format", re.I)  # errors of a model that can't be told not to think


class OllamaClient:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport
        self._clients: dict[str, httpx.AsyncClient] = {}
        self.point(base_url)
        self.card = Card()
        self.used: set[str] = set()  # the models the app has asked for something since it started
        self._embedders: set[str] = set()
        self.doing: list[str] = []  # what it is being asked right now, by purpose
        self._details: dict[tuple[str, str], ModelInfo] = {}
        self._show_limit = asyncio.Semaphore(4)
        self._quiet: dict[str, bool] = {}  # models that think though Ollama doesn't list it: can they be told not to?

    def point(self, url: str) -> None:
        """Talk to the Ollama at this address from now on. What is running at another one ends there."""
        self.base_url = url.rstrip("/")
        if self.base_url not in self._clients:
            # Loading a big model from disk can take minutes, so reads wait long; connecting does not.
            self._clients[self.base_url] = httpx.AsyncClient(base_url=self.base_url, transport=self._transport, timeout=httpx.Timeout(600, connect=3), trust_env=False)
        self._http = self._clients[self.base_url]
        self._quiet = {}  # another version may do it differently

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()

    def _down(self) -> LLMUnavailable:
        return LLMUnavailable(OWN_DOWN if self.base_url.endswith(":11435") else DOWN.format(url=self.base_url))

    def pull(self, name: str) -> AsyncIterator[dict]:
        """Ollama gets a model and says how far it is. If this is broken off, the next time goes on from there."""
        return self._told("/api/pull", {"model": name}, name)

    async def _told(self, path: str, body: dict, name: str) -> AsyncIterator[dict]:
        try:
            async with self._http.stream("POST", path, json={**body, "stream": True}) as response:
                if not response.is_success:
                    raise LLMError(f"Ollama reported an error: {(await response.aread()).decode('utf-8', 'replace')[:300]}")
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    said = json.loads(line)
                    if said.get("error"):
                        raise LLMError(f"Ollama reported an error: {said['error']}")
                    yield said
            self._quiet.pop(name, None)
        except httpx.ConnectError as exc:
            raise self._down() from exc

    async def add_file(self, path, sha256: str, step: Callable[[int], None]) -> None:
        """Gives Ollama a file for a model that is put together afterwards. `step` hears of every block."""
        where, size = f"/api/blobs/sha256:{sha256}", os.path.getsize(path)

        async def blocks():
            with open(path, "rb") as file:
                while block := await asyncio.to_thread(file.read, 1 << 20):
                    step(len(block))
                    yield block
        try:
            if (await self._http.head(where)).is_success:
                return step(size)
            response = await self._http.post(where, content=blocks(), headers={"Content-Length": str(size)})
        except httpx.ConnectError as exc:
            raise self._down() from exc
        except httpx.TransportError as exc:
            raise LLMError("Ollama broke off while it took the file") from exc
        if not response.is_success:
            raise LLMError(f"Ollama didn't take the file: {response.text[:300]}")

    def create(self, name: str, files: dict[str, str], more: dict) -> AsyncIterator[dict]:
        """Puts a model together from files it was given. `files`: name -> checksum."""
        return self._told("/api/create", {"model": name, "files": {n: f"sha256:{s}" for n, s in files.items()}, **more}, name)

    async def delete(self, name: str) -> None:
        try:
            response = await self._http.request("DELETE", "/api/delete", json={"model": name}, timeout=60)
        except httpx.TransportError as exc:
            raise self._down() from exc
        if not response.is_success and response.status_code != 404:
            raise LLMError("Ollama couldn't delete the model.")

    async def list_models(self) -> list[ModelInfo]:
        try:
            response = await self._http.get("/api/tags", timeout=10)
            response.raise_for_status()
            entries = response.json().get("models") or []
            models = await asyncio.gather(*(self._describe(e) for e in entries))
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            raise self._down() from exc
        return sorted(models, key=lambda m: m.name.lower())

    async def _describe(self, entry: dict) -> ModelInfo:
        key = (entry["name"], entry.get("digest", ""))
        if key in self._details:
            return self._details[key]
        details = entry.get("details") or {}
        info = ModelInfo(
            name=entry["name"],
            size=entry.get("size", 0),
            parameters=details.get("parameter_size", ""),
            quantization=details.get("quantization_level", ""),
            family=details.get("family", ""),
        )
        async with self._show_limit:
            response = await self._http.post("/api/show", json={"model": info.name}, timeout=20)
        if response.is_success:
            shown = response.json()
            info.context_length = next(
                (v for k, v in (shown.get("model_info") or {}).items() if k.endswith(".context_length")),
                None,
            )
            info.layers = next((v for k, v in (shown.get("model_info") or {}).items() if k.endswith(".block_count")), None)
            info.capabilities = shown.get("capabilities") or ["completion"]
            info.own_options = _own_options(shown.get("parameters") or "")
            self._details[key] = info
        else:
            # One unreadable model should not hide the rest of the menu.
            info.capabilities = ["completion"]
        return info

    async def unload_all(self, only: set[str] | None = None) -> list[str]:
        """Free the graphics card, and wait until it is. The models stay installed and load again when next used. Returns which ones left."""
        deadline, asked = time.monotonic() + UNLOAD_WAIT, set()
        while names := [n for n in await self.loaded() if only is None or n in only]:
            if time.monotonic() > deadline:
                raise LLMError(f"The story model {names[0]} doesn't leave the graphics card. Another program may be using it. Try again later.")
            for name in set(names) - asked:
                try:
                    await self._http.post("/api/generate", json={"model": name, "keep_alive": 0}, timeout=60)
                except httpx.TransportError as exc:
                    raise self._down() from exc
            asked |= set(names)
            await asyncio.sleep(0.2)
        return sorted(asked)

    async def rest(self) -> None:
        """The small model of the search by meaning gives its memory back too. It comes back when it is needed."""
        for name in self._embedders:
            try:
                await self._http.post("/api/generate", json={"model": name, "keep_alive": 0}, timeout=10)
            except httpx.TransportError:
                pass

    async def loaded(self) -> list[str]:
        """Without the small model of the search by meaning: it is on the processor, in nobody's way, and may come back at any moment."""
        try:
            response = await self._http.get("/api/ps", timeout=10)
            return [e["name"] for e in response.json().get("models") or [] if e["name"] not in self._embedders]
        except (httpx.TransportError, ValueError) as exc:
            raise self._down() from exc

    async def in_memory(self) -> list[dict] | None:
        """Every model that is loaded, with its bytes and how many of them are on the graphics card. None when Ollama doesn't answer. Loads nothing."""
        try:
            response = await self._http.get("/api/ps", timeout=3)
            return [{"name": e["name"], "size": e.get("size") or 0, "on_card": e.get("size_vram") or 0} for e in response.json().get("models") or []]
        except (httpx.TransportError, ValueError):
            return None

    async def embed(self, name: str, texts: list[str], timeout: float) -> list[list[float]]:
        """What texts mean, as numbers. On the processor, so that nothing leaves the graphics card for it."""
        self._embedders.add(name)
        body = {"model": name, "input": texts, "truncate": True, "keep_alive": "30m", "options": {"num_gpu": 0, "num_ctx": 4096, "num_thread": min(8, os.cpu_count() or 4)}}
        try:
            response = await self._http.post("/api/embed", json=body, timeout=timeout)
            response.raise_for_status()
            found = response.json().get("embeddings") or []
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMError(f"The model {name} didn't answer: {type(exc).__name__}") from exc
        if len(found) != len(texts):
            raise LLMError(f"The model {name} gave no usable answer.")
        return found

    async def placement(self, name: str) -> tuple[int, int]:
        """(bytes this loaded model takes, how many of them on the graphics card)"""
        try:
            response = await self._http.get("/api/ps", timeout=10)
            entry = next((m for m in response.json().get("models") or [] if m["name"] == name), {})
            return entry.get("size") or 0, entry.get("size_vram") or 0
        except (httpx.TransportError, ValueError) as exc:
            raise self._down() from exc

    async def require_model(self, name: str) -> ModelInfo:
        for model in await self.list_models():
            if model.name == name and "completion" in model.capabilities:
                return model
        raise ModelMissing(MISSING.format(name=name))

    async def chat(self, request: ChatRequest) -> AsyncIterator[Chunk]:
        info = await self.require_model(request.model)
        self.used.add(request.model)
        body = {
            "model": request.model,
            "messages": request.messages,
            "stream": True,
            "options": {**request.options, "num_predict": request.max_tokens},
            "keep_alive": request.keep_alive,
            # We trim old turns ourselves. Ask for an error rather than a silently cut prompt.
            "truncate": False,
            "shift": False,
        }
        if request.schema:
            body["format"] = request.schema
        listed = "thinking" in info.capabilities
        if listed:
            body["think"] = request.think
        elif self._quiet.get(request.model):
            body["think"] = False
        kept = calls.current.get()
        call = kept and kept.begin(request.purpose, json.dumps(body, ensure_ascii=False))
        self.doing.append(request.purpose)
        told = refused = False  # has any text come; did it fail when told not to think?
        try:
            while True:
                trial, again = not listed and "think" in body, False
                try:
                    async with aclosing(self._answer(body)) as answer:
                        async for data in answer:
                            message = data.get("message") or {}
                            text, thinking = message.get("content") or "", message.get("thinking") or ""
                            if thinking and not (text or told or listed or trial or refused) and request.model not in self._quiet:
                                again = True  # its thoughts would use up the room for the reply, so it is asked once more without them
                                break
                            if text:
                                told = True
                                if trial:
                                    self._quiet.setdefault(request.model, True)
                            if data.get("done") and refused:
                                self._quiet.setdefault(request.model, False)
                            if call:
                                call["answer"] += text
                                call["thinking"] += thinking
                                call["stats"] = _stats(data) if data.get("done") else {}
                            yield Chunk(text=text, thinking=bool(thinking), done=bool(data.get("done")), stats=_stats(data) if data.get("done") else {})
                except LLMError as exc:
                    if not trial or isinstance(exc, ModelMissing):
                        raise
                    if NOT_WITHOUT.search(str(exc)):
                        self._quiet[request.model] = False
                    if told:
                        raise
                    refused = True
                    del body["think"]
                else:
                    if not again:
                        return
                    body["think"] = False
                if call:  # the log shows what the answer came from
                    call |= {"sent": json.dumps(body, ensure_ascii=False), "answer": "", "thinking": "", "stats": {}}
        except httpx.ConnectError as exc:
            raise self._noted(call, self._down()) from exc
        except httpx.TransportError as exc:
            raise self._noted(call, LLMError("The connection to Ollama broke while it was writing. Try Retry.")) from exc
        except LLMError as exc:
            raise self._noted(call, exc)
        finally:
            self.doing.remove(request.purpose)
            if call:
                kept.end(call)

    async def _answer(self, body: dict) -> AsyncIterator[dict]:
        sent = json.dumps(body, ensure_ascii=False).encode()
        async with self.card.writing(), self._http.stream("POST", "/api/chat", content=sent, headers={"Content-Type": "application/json"}) as response:
            if not response.is_success:
                raw = (await response.aread()).decode("utf-8", "replace")
                try:
                    raw = json.loads(raw).get("error", raw)
                except (ValueError, AttributeError):
                    pass
                if response.status_code == 404:
                    raise ModelMissing(MISSING.format(name=body["model"]))
                raise LLMError(f"Ollama reported an error: {raw}")
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                if data.get("error"):
                    raise LLMError(f"Ollama reported an error: {data['error']}")
                yield data

    @staticmethod
    def _noted(call: dict | None, problem: LLMError) -> LLMError:
        if call:
            call["error"] = str(problem)
        return problem


def _own_options(parameters: str) -> dict:
    """Parse the `temperature 0.7` lines that /api/show returns."""
    wanted = {"temperature", "top_p", "top_k", "min_p", "repeat_penalty", "repeat_last_n", "presence_penalty", "draft_num_predict"}
    out = {}
    for line in parameters.splitlines():
        name, _, value = line.strip().partition(" ")
        if name in wanted:
            try:
                out[name] = float(value)
            except ValueError:
                pass
    return out


def _stats(data: dict) -> dict:
    tokens, nanos = data.get("eval_count") or 0, data.get("eval_duration") or 0
    return {
        "prompt_tokens": data.get("prompt_eval_count"),
        "prompt_cached": data.get("prompt_eval_cached_count"),
        "prompt_seconds": round((data.get("prompt_eval_duration") or 0) / 1e9, 2),
        "tokens": tokens,
        "tokens_per_second": round(tokens / nanos * 1e9, 1) if nanos else None,
        "load_seconds": round((data.get("load_duration") or 0) / 1e9, 1),
        "finish": data.get("done_reason"),
    }
