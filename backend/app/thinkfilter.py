"""Removes reasoning that a model writes inline, for models Ollama does not split itself."""

PAIRS = {
    "<think>": "</think>",
    "<thinking>": "</thinking>",
    "<|channel>thought": "<channel|>",
}
CLOSERS = tuple(PAIRS.values())
ALL_TAGS = tuple(PAIRS) + CLOSERS


class ThinkFilter:
    """Feed streamed text in; get story text out. Tags may be split across chunks.

    `feed` returns (reset, text). reset is True when a closing tag arrives without an opening one:
    everything emitted before it was reasoning and must be thrown away.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._closer: str | None = None

    @property
    def thinking(self) -> bool:
        return self._closer is not None

    def feed(self, chunk: str) -> tuple[bool, str]:
        self._buffer += chunk
        reset, out = False, ""
        while True:
            tags = (self._closer,) if self._closer else ALL_TAGS
            hits = [(i, -len(t), t) for t in tags if (i := self._buffer.find(t)) >= 0]
            if not hits:
                break
            index, _, tag = min(hits)
            before, self._buffer = self._buffer[:index], self._buffer[index + len(tag):]
            if self._closer:
                self._closer = None
            elif tag in PAIRS:
                out += before
                self._closer = PAIRS[tag]
            else:
                reset, out = True, ""
        held = _partial_tag_length(self._buffer, tags)
        safe = len(self._buffer) - held
        if not self._closer:
            out += self._buffer[:safe]
        self._buffer = self._buffer[safe:]
        return reset, out

    def finish(self) -> str:
        rest = "" if self._closer else self._buffer
        self._buffer = ""
        return rest


def _partial_tag_length(text: str, tags: tuple[str, ...]) -> int:
    for size in range(min(len(text), max(map(len, tags)) - 1), 0, -1):
        if any(tag.startswith(text[-size:]) for tag in tags):
            return size
    return 0
