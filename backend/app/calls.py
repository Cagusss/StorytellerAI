"""Keeps exactly what was sent to the text model for a reply, and what came back, for the log."""
import json
import logging
import sqlite3
import time
from contextvars import ContextVar

log = logging.getLogger(__name__)

# What each question to the helper is for, by the shape of its answer.
PURPOSES = {
    "narrator": "Narrator", "Judgement": "Judge", "Ruling": "Judge", "WorldUpdate": "Record keeper", "LivingUpdate": "Record keeper", "BondUpdate": "Record keeper", "LivingBondUpdate": "Record keeper", "Collected": "Looking for lasting facts", "Turns": "Companions in a fight", "Verdicts": "What the party thinks", "Moment": "Is it a moment for a request?", "AskedList": "Answers to requests", "Whereabouts": "Did the place change?", "OnlyYou": "Did something reach only you?",
    "Card": "Writing a world card", "Openings": "Writing openings", "MainCharacter": "Making a main character", "CardIdea": "Writing a character card", "Apart": "Telling clothes from looks", "Summary": "Summing up an earlier part", "Mixed": "Picking what is easily mixed up", "QuestFacts": "Working out a quest", "SituationFacts": "Working out the story", "ReadAsStranger": "Reading the facts like a stranger", "Kept": "Keeping the facts", "Options": "Three ways to go on", "question": "Answering your question", "ReplyCheck": "Checking the reply", "Follow": "Keeping the plan up to date", "StoryIdea": "Planning the story", "SceneIdea": "Planning the scene", "size": "Trying a context size", "ready": "Reading the story ahead", "ImagePrompt": "Writing a picture prompt",
}


class Calls:
    """The calls made for one reply. They wait here until the reply is saved; later ones, such as new cards, are saved at once."""

    def __init__(self, store, story_id: str, keep: int | None):
        self.store, self.story_id, self.keep = store, story_id, keep
        self.waiting: list[dict] = []
        self.entry: tuple[int, int] | None = None

    def begin(self, purpose: str, sent: str) -> dict:
        return {"purpose": purpose, "sent": sent, "answer": "", "thinking": "", "stats": {}, "error": "", "began": time.monotonic()}

    def end(self, call: dict) -> None:
        call["seconds"] = round(time.monotonic() - call.pop("began"), 1)
        self.waiting.append(call)
        if self.entry:
            self._write()

    def belongs_to(self, turn_id: int, version: int) -> None:
        self.entry = (turn_id, version)
        self._write()

    def _write(self) -> None:
        calls, self.waiting = self.waiting, []
        try:
            self.store.save_calls(self.story_id, *self.entry, calls, self.keep)
        except sqlite3.IntegrityError:
            pass  # the reply was taken back meanwhile
        except Exception:  # keeping a record must never cost a reply
            log.exception("Saving what was sent failed")


current: ContextVar[Calls | None] = ContextVar("calls", default=None)


def named(purpose: str) -> str:
    return PURPOSES.get(purpose) or PURPOSES.get(purpose.removesuffix("Facts").removesuffix("Fate").removesuffix("Day"), "")


# As the player reads it while it runs, where the name for the log is a role or a question.
RUNNING = {
    "Narrator": "Writing the reply", "Judge": "Weighing your action", "Record keeper": "Noting what changed", "Did the place change?": "Noting what changed", "Did something reach only you?": "Noting what changed",
    "What the party thinks": "Weighing your action", "Is it a moment for a request?": "Getting the reply ready", "Answers to requests": "Noting what changed", "Three ways to go on": "Thinking of ideas for what to do next",
    "Companions in a fight": "Deciding what your companions do",
}


def running(purpose: str) -> str:
    return RUNNING.get(name := named(purpose), name) or "Working for the story"


def shown(row: dict) -> dict:
    """One saved call as the page gets it."""
    sent = json.loads(row["sent"])
    return {
        "id": row["id"], "purpose": named(row["purpose"]) or row["purpose"] or "Other", "narrator": row["purpose"] == "narrator", "version": row["version"],
        "model": sent.get("model", ""), "messages": sent.get("messages", []), "rest": {k: v for k, v in sent.items() if k not in ("model", "messages")},
        "raw": row["sent"], "answer": row["answer"], "thinking": row["thinking"], "stats": row["stats"], "seconds": row["seconds"], "error": row["error"],
    }
