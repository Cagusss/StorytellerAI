"""App-wide settings. Everything here can be overridden by environment variables."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_NAME = "stories.db"

# 16k leaves room on a 24 GB card for a ~18 GB model plus its context cache.
DEFAULT_NUM_CTX = 16384
DEFAULT_MAX_TOKENS = 600


@dataclass
class Config:
    """Where everything is saved: a given path, else STORYTELLER_DB, else the folder chosen in the settings, else `data`."""
    db_path: Path | None = None
    ollama_url: str = field(
        default_factory=lambda: os.environ.get("STORYTELLER_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    dist_dir: Path = ROOT / "frontend" / "dist"
    worlds: Path = ROOT / "worlds"  # ready-made ones that came with the app
    choice_file: Path = ROOT / "storage.json"  # not in the database, because that is found with it
    home: Path = ROOT / "data"
    work: Path | None = None  # what the app itself needs: logs, and the files of its own Forge and ComfyUI
    fixed: bool = False  # the environment decides, so the settings can't
    before: str | None = None  # the folder in use before this one
    problem: str = ""  # why the chosen folder can't be used now

    def __post_init__(self):
        if self.db_path is None and (given := os.environ.get("STORYTELLER_DB")):
            self.db_path, self.fixed = Path(given), True
        if self.db_path is None:
            self.db_path, self.work = self._chosen(), self.home
        self.work = self.work or self.db_path.parent

    def _chosen(self) -> Path:
        if not self.choice_file.exists():
            return self.home / DB_NAME
        try:
            said = json.loads(self.choice_file.read_text(encoding="utf-8-sig"))
            folder, self.before = Path(said["folder"]), said.get("before")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.problem = f"The file {self.choice_file}, which says where your stories are, can't be read."
            return self.home / DB_NAME
        try:
            found = (folder / DB_NAME).is_file()
        except OSError:
            found = False
        if not found:
            self.problem = f"Your stories are saved in {folder}, but " + (f"there is no {DB_NAME} in it now." if folder.is_dir() else "that folder can't be found.")
        return folder / DB_NAME
