"""Decides which model does what, with which options, and gets structured answers out of any of them."""
import json
from contextvars import ContextVar
from functools import lru_cache
from typing import Annotated, Literal, TypeVar

from pydantic import BaseModel, Field, ValidationError

from . import resources
from .config import DEFAULT_MAX_TOKENS, DEFAULT_NUM_CTX
from .llm import ChatRequest, LLMClient, LLMError, ModelInfo
from .settings import Values
from .store import Store
from .thinkfilter import ThinkFilter

T = TypeVar("T", bound=BaseModel)

# True while the player waits for a reply. What is asked then goes to the narrator, because changing to the helper
# and back takes longer than any of these questions.
waiting: ContextVar[bool] = ContextVar("waiting", default=False)

# Reasoning counts against the reply limit in Ollama, so give it its own room.
THINKING_ALLOWANCE = 2048


class Profile(BaseModel):
    """How one model is run. None means the model's or Ollama's own value."""

    num_ctx: Annotated[int, Field(ge=2048, le=1048576)] = DEFAULT_NUM_CTX
    auto_ctx: bool = False  # use the size found by fit.py in place of num_ctx
    best_ctx: Annotated[int, Field(ge=2048, le=1048576)] | None = None
    max_tokens: Annotated[int, Field(ge=50, le=8192)] = DEFAULT_MAX_TOKENS
    temperature: Annotated[float, Field(ge=0, le=2)] | None = None
    top_p: Annotated[float, Field(ge=0, le=1)] | None = None
    top_k: Annotated[int, Field(ge=0, le=1000)] | None = None
    min_p: Annotated[float, Field(ge=0, le=1)] | None = None
    repeat_penalty: Annotated[float, Field(ge=0.5, le=2)] | None = None
    repeat_last_n: Annotated[int, Field(ge=-1, le=4096)] | None = None  # how far back the penalty looks; -1: over everything
    presence_penalty: Annotated[float, Field(ge=0, le=2)] | None = None
    think: bool = False
    num_gpu: Annotated[int, Field(ge=0, le=999)] | None = None
    draft_num_predict: Annotated[int, Field(ge=0, le=8)] | None = None  # words guessed ahead; takes graphics memory
    keep_alive: Literal["5m", "15m", "60m", "-1m"] = "15m"

    def options(self) -> dict:
        names = ("num_ctx", "temperature", "top_p", "top_k", "min_p", "repeat_penalty", "repeat_last_n", "presence_penalty", "num_gpu", "draft_num_predict")
        return {n: v for n in names if (v := getattr(self, n)) is not None}


class NoModel(LLMError):
    code = "no_model"
    status = 409


class StructuredError(LLMError):
    code = "bad_structure"


def field_guide(schema: dict) -> str:
    """The descriptions in a JSON schema, as a plain indented list."""
    lines: list[str] = []

    def walk(node: dict, depth: int) -> None:
        for name, prop in node.get("properties", {}).items():
            text = prop.get("description", "")
            if choices := prop.get("enum"):
                text += (". " if text else "") + "One of: " + ", ".join(c or '""' for c in choices)
            inner = next((o for o in (prop, prop.get("items", {}), *prop.get("anyOf", [])) if "$ref" in o), None)
            if text or inner:
                lines.append(f"{'  ' * depth}- {name}: {text}".rstrip(": "))
            if inner:
                walk(schema["$defs"][inner["$ref"].split("/")[-1]], depth + 1)

    walk(schema, 0)
    return "\n".join(lines)


@lru_cache(maxsize=1)
def _card_size() -> int:
    return (resources.graphics() or {}).get("total") or 24 * 10**9


def beside_voices(info: ModelInfo) -> int:
    """How many layers leave room for the voice model, which takes about 7 GB, and 4 GB for Windows. Ollama alone would fill the card and slow both down."""
    room = _card_size() - 11.2 * 10**9 - 1.5 * 10**9
    return max(0, min(info.layers, int(room / (info.size / info.layers)))) if info.size else info.layers


class Roles:
    def __init__(self, store: Store, client: LLMClient):
        self.store = store
        self.client = client

    def values(self, story_id: str | None = None) -> Values:
        return Values(self.store.get_settings(), self.store.get_settings(story_id) if story_id else None)

    def model_name(self, role: str, story_id: str | None) -> str:
        values = self.values(story_id)
        name = values["models.narrator"]
        if role == "helper":
            name = values["models.helper"] or name
        if not name:
            raise NoModel("No narrator model is chosen yet. Pick one in the settings.")
        return name

    def two_models(self, story_id: str | None) -> bool:
        """Does changing between narrator and helper mean loading another model?"""
        values = self.values(story_id)
        return bool(values["models.helper"]) and values["models.helper"] != values["models.narrator"]

    def profile(self, info: ModelInfo) -> Profile:
        saved = self.store.get_profile(info.name)
        if saved["profile"]:
            profile = Profile(**saved["profile"])
            return profile.model_copy(update={"num_ctx": profile.best_ctx}) if profile.auto_ctx and profile.best_ctx else profile
        return Profile(num_ctx=min(DEFAULT_NUM_CTX, info.context_length or DEFAULT_NUM_CTX))

    async def pick(self, role: str, story_id: str | None) -> tuple[ModelInfo, Profile]:
        info = await self.client.require_model(self.model_name(role, story_id))
        profile, values = self.profile(info), self.values(story_id)
        if profile.num_gpu is None and info.layers and values["voices.engine"] == "natural" and values["voices.card"] == "both":
            profile = profile.model_copy(update={"num_gpu": beside_voices(info)})
        return info, profile

    # --- structured answers ---

    async def ask(self, story_id: str | None, system: str, user: str, shape: type[T], max_tokens: int = 700) -> T:
        info, profile = await self.pick("narrator" if waiting.get() else "helper", story_id)
        test = self.store.get_profile(info.name)["test"] or {}
        return await self.ask_model(info, profile, system, user, shape, max_tokens, test.get("json") != "prompt")

    async def ask_model(
        self, info: ModelInfo, profile: Profile, system: str, user: str, shape: type[T],
        max_tokens: int = 700, native: bool = True,
    ) -> T:
        """Try Ollama's JSON mode, then JSON asked for in the prompt, then one repair."""
        system += "\n\nWrite every text in English."
        if native:
            try:
                return await self.ask_native(info, profile, system, user, shape, max_tokens)
            except ValueError:
                pass
        return await self.ask_in_prompt(info, profile, system, user, shape, max_tokens)

    async def ask_native(self, info, profile: Profile, system: str, user: str, shape: type[T], max_tokens: int) -> T:
        schema = shape.model_json_schema()
        # Ollama uses the schema only to constrain the answer; the model never sees the descriptions in it.
        guide = field_guide(schema)
        messages = [
            {"role": "system", "content": f"{system}\n\nFields of your answer:\n{guide}" if guide else system},
            {"role": "user", "content": user},
        ]
        return _parse(await self._complete(info, profile, messages, max_tokens, schema, purpose=getattr(shape, "__name__", "Card")), shape)

    async def ask_in_prompt(self, info, profile: Profile, system: str, user: str, shape: type[T], max_tokens: int) -> T:
        messages = [
            {"role": "system", "content": f"{system}\n\nAnswer with one JSON object and nothing else. It must match "
             f"this JSON schema:\n{json.dumps(shape.model_json_schema())}"},
            {"role": "user", "content": user},
        ]
        answer = await self._complete(info, profile, messages, max_tokens, purpose=getattr(shape, "__name__", "Card"))
        try:
            return _parse(answer, shape)
        except ValueError as problem:
            messages += [
                {"role": "assistant", "content": answer or "(empty)"},
                {"role": "user", "content": f"That was not usable: {problem}\nSend only the corrected JSON object."},
            ]
        try:
            return _parse(await self._complete(info, profile, messages, max_tokens, purpose=getattr(shape, "__name__", "Card")), shape)
        except ValueError as exc:
            raise StructuredError(f"{info.name} didn't give a usable structured answer.") from exc

    async def suggest(self, info, profile: Profile, messages: list[dict], shape: type[T], max_tokens: int) -> T:
        """An answer in the narrator's own conversation, so its cached story is used again."""
        try:
            return _parse(await self._complete(info, profile, messages, max_tokens, shape.model_json_schema(), 0.8, getattr(shape, "__name__", "Card")), shape)
        except ValueError:
            pass
        try:
            return _parse(await self._complete(info, profile, messages, max_tokens, None, 0.5, getattr(shape, "__name__", "Card")), shape)
        except ValueError as exc:
            raise StructuredError(f"{info.name} didn't give usable ideas. Try again.") from exc

    async def _complete(self, info, profile: Profile, messages, max_tokens: int, schema=None, temperature=0.3, purpose: str = "") -> str:
        # Same num_ctx and GPU layers as the narrator's calls, so sharing one model never reloads it.
        request = ChatRequest(
            info.name, messages, max_tokens, {**profile.options(), "temperature": temperature, "presence_penalty": 0}, False,
            profile.keep_alive, schema, purpose,
        )
        thoughts, text = ThinkFilter(), ""
        async for chunk in self.client.chat(request):
            reset, piece = thoughts.feed(chunk.text)
            text = piece if reset else text + piece
        return text + thoughts.finish()


def _parse(text: str, shape: type[T]) -> T:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("there was no JSON object in it")
    try:
        return shape.model_validate_json(text[start:end + 1])
    except ValidationError as exc:
        first = exc.errors()[0]
        raise ValueError(f"{'.'.join(map(str, first['loc'])) or 'JSON'}: {first['msg']}") from exc
