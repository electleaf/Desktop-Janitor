"""Central configuration for The Desktop Janitor.

Settings are loaded from a ``.env`` file (see ``.env.example``) via
``pydantic-settings``. This module also defines the fixed category taxonomy the
LLM must choose from, the rules for ignoring temporary files, and the directories
the app uses for its own bookkeeping.

The app NEVER renames files or folders. It only moves files into category folders.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# ---------------------------------------------------------------------------
# Category taxonomy
# ---------------------------------------------------------------------------
# The classifier is constrained to pick exactly one of these top-level
# categories. Keeping this list fixed prevents the LLM from inventing an endless
# sprawl of folder names. The descriptions are fed to the model as guidance.
CATEGORIES: dict[str, str] = {
    "Documents": "General documents: text, word processing, markdown, notes, reports, letters.",
    "Invoices & Receipts": "Bills, invoices, receipts, order confirmations, statements, tax forms.",
    "Spreadsheets & Data": "Spreadsheets and tabular/structured data: csv, xlsx, json, tsv, parquet.",
    "Images & Screenshots": "Photos, screenshots, diagrams, scanned pages, and other images.",
    "Code & Scripts": "Source code, scripts, config files, notebooks, and developer snippets.",
    "Installers & Executables": "Application installers and executables: exe, msi, dmg, deb, appimage.",
    "Archives": "Compressed archives and disk images: zip, rar, 7z, tar, gz, iso.",
    "Audio & Video": "Media files: music, podcasts, movies, recordings, video clips.",
    "Ebooks": "Ebooks and long-form reading: epub, mobi, azw, and book-style PDFs.",
    "Misc": "Anything that does not clearly fit another category.",
}

# Files whose extension matches these are treated as still being written and are
# ignored until they are renamed to their final extension by the source app.
IGNORE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".tmp",
        ".temp",
        ".crdownload",  # Chrome / Edge partial download
        ".part",  # Firefox partial download
        ".download",  # Safari partial download
        ".partial",
        ".opdownload",  # Opera partial download
        ".!ut",  # uTorrent partial
        ".aria2",
    }
)

# Filename prefixes/patterns to ignore outright (lock files, OS cruft).
IGNORE_PREFIXES: tuple[str, ...] = ("~$", ".~", "~")
IGNORE_NAMES: frozenset[str] = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})

# Name of the review folder (created under OUTPUT_DIR) for low-confidence files.
UNSORTED_FOLDER_NAME = "_Unsorted"

# Folder (under OUTPUT_DIR) holding the Janitor's own state (sqlite ledger, logs).
STATE_FOLDER_NAME = ".janitor"


class Settings(BaseSettings):
    """Runtime configuration loaded from the environment / ``.env`` file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # NoDecode stops pydantic-settings from trying to JSON-parse the env value;
    # the comma-separated string is handled by the validator below instead.
    watch_dirs: Annotated[list[Path], NoDecode] = Field(default_factory=list)
    output_dir: Path = Field(default=Path.home() / "Organized")

    ollama_model: str = "qwen2.5:3b"
    ollama_host: str = "http://localhost:11434"

    confidence_threshold: float = 0.55
    stable_check_seconds: float = 2.0
    stable_poll_interval: float = 1.0

    # Max bytes of text pulled from a document for the preview sent to the LLM.
    preview_max_chars: int = 4000
    # Max PDF pages scanned for a text preview.
    pdf_max_pages: int = 2
    # Number of retries when a move fails because the file is locked (Windows).
    move_retries: int = 5
    move_retry_delay: float = 1.0

    @field_validator("watch_dirs", mode="before")
    @classmethod
    def _split_watch_dirs(cls, value: object) -> object:
        """Allow WATCH_DIRS to be given as a comma-separated string in .env."""
        if isinstance(value, str):
            return [p.strip() for p in value.split(",") if p.strip()]
        return value

    @property
    def unsorted_dir(self) -> Path:
        return self.output_dir / UNSORTED_FOLDER_NAME

    @property
    def state_dir(self) -> Path:
        return self.output_dir / STATE_FOLDER_NAME

    @property
    def db_path(self) -> Path:
        return self.state_dir / "janitor.db"

    @property
    def log_path(self) -> Path:
        return self.state_dir / "janitor.log"

    def category_names(self) -> list[str]:
        return list(CATEGORIES.keys())

    def is_within_output(self, path: Path) -> bool:
        """True if *path* lives inside the managed OUTPUT_DIR tree.

        Used to make sure we never re-process (and endlessly reshuffle) files we
        have already organized.
        """
        try:
            path.resolve().relative_to(self.output_dir.resolve())
            return True
        except (ValueError, OSError):
            return False


def load_settings() -> Settings:
    """Build a :class:`Settings` instance from the environment."""
    return Settings()
