"""The small interface the rest of the app uses to talk to a text model."""
from dataclasses import dataclass, field
from typing import AsyncIterator, Protocol

from .card import Card


class LLMError(Exception):
    """A problem worth showing to the player as written."""

    code = "llm_error"
    status = 502


class LLMUnavailable(LLMError):
    code = "ollama_down"
    status = 503


class ModelMissing(LLMError):
    code = "model_missing"
    status = 409


@dataclass
class ModelInfo:
    name: str
    size: int = 0
    parameters: str = ""
    quantization: str = ""
    family: str = ""
    context_length: int | None = None
    layers: int | None = None
    capabilities: list[str] = field(default_factory=list)
    # The sampling values the model itself was packaged with, shown where a profile leaves them unset.
    own_options: dict = field(default_factory=dict)


@dataclass
class ChatRequest:
    model: str
    messages: list[dict]
    max_tokens: int
    options: dict = field(default_factory=dict)  # num_ctx, temperature, num_gpu...
    think: bool = False
    keep_alive: str = "15m"
    schema: dict | None = None  # ask for JSON of this shape
    purpose: str = "narrator"  # for the log


@dataclass
class Chunk:
    text: str = ""
    thinking: bool = False
    done: bool = False
    stats: dict = field(default_factory=dict)


class LLMClient(Protocol):
    card: Card
    doing: list[str]

    async def list_models(self) -> list[ModelInfo]: ...

    async def require_model(self, name: str) -> ModelInfo: ...

    def chat(self, request: ChatRequest) -> AsyncIterator[Chunk]: ...

    async def loaded(self) -> list[str]: ...

    async def placement(self, name: str) -> tuple[int, int]: ...

    async def in_memory(self) -> list[dict] | None: ...

    async def embed(self, name: str, texts: list[str], timeout: float) -> list[list[float]]: ...

    async def rest(self) -> None: ...

    async def unload_all(self, only: set[str] | None = None) -> list[str]: ...

    async def close(self) -> None: ...
