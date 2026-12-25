"""Whose turn it is on the graphics card, when the story model and the image maker don't fit together."""
import asyncio
from contextlib import asynccontextmanager


class Card:
    def __init__(self) -> None:
        self._writing = 0  # requests the story model is answering now
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._free = asyncio.Event()
        self._free.set()

    @property
    def drawing(self) -> bool:
        return not self._free.is_set()

    @asynccontextmanager
    async def writing(self):
        """Around every request to the story model: it waits for a picture, so it can't load beside one."""
        await self._free.wait()
        self._writing += 1
        self._quiet.clear()
        try:
            yield
        finally:
            self._writing -= 1
            if not self._writing:
                self._quiet.set()

    def take(self) -> None:
        """For a picture. New requests wait from now on; `quiet` tells when the running ones are done."""
        self._free.clear()

    async def quiet(self) -> None:
        await self._quiet.wait()

    def give_back(self) -> None:
        self._free.set()

    async def free(self) -> None:
        await self._free.wait()
