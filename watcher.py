"""Watchdog layer: turn file-system events into candidate paths on a queue.

The handler does only cheap filtering (directories, temp extensions, ignored
names, and anything already inside the managed output tree) and immediately
enqueues survivors. The slower "is the file finished writing?" stability check
lives in :func:`wait_until_stable`, which the worker thread calls so the
watchdog observer thread never blocks.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from queue import Queue

from watchdog.events import (
    FileSystemEvent,
    FileSystemEventHandler,
)

from config import (
    IGNORE_EXTENSIONS,
    IGNORE_NAMES,
    IGNORE_PREFIXES,
    Settings,
)

logger = logging.getLogger(__name__)


def should_ignore(path: Path, settings: Settings) -> bool:
    """Cheap, synchronous check for files we never want to process."""
    name = path.name
    lower_name = name.lower()

    if name.startswith(IGNORE_PREFIXES):
        return True
    if lower_name in IGNORE_NAMES:
        return True
    if path.suffix.lower() in IGNORE_EXTENSIONS:
        return True
    if settings.is_within_output(path):
        return True
    return False


def wait_until_stable(path: Path, settings: Settings) -> bool:
    """Block until *path* stops changing size, or return False if it vanished.

    A file is considered ready once its size is unchanged across the configured
    stability window. Handles the common case of a download/copy still in flight.
    """
    deadline_window = settings.stable_check_seconds
    poll = max(settings.stable_poll_interval, 0.1)

    last_size = -1
    stable_for = 0.0
    while True:
        try:
            size = path.stat().st_size
        except (FileNotFoundError, OSError):
            return False

        if size == last_size:
            stable_for += poll
            if stable_for >= deadline_window:
                return True
        else:
            stable_for = 0.0
            last_size = size

        time.sleep(poll)


class JanitorEventHandler(FileSystemEventHandler):
    """Pushes candidate file paths onto a queue for the worker to process."""

    def __init__(self, queue: "Queue[Path]", settings: Settings) -> None:
        super().__init__()
        self._queue = queue
        self._settings = settings

    def _handle(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        path = Path(str(event.src_path))
        if should_ignore(path, self._settings):
            logger.debug("Ignoring %s", path)
            return
        logger.debug("Enqueue candidate %s", path)
        self._queue.put(path)

    def on_created(self, event: FileSystemEvent) -> None:
        self._handle(event)

    def on_modified(self, event: FileSystemEvent) -> None:
        self._handle(event)

    def on_moved(self, event: FileSystemEvent) -> None:
        # A rename into the folder (e.g. browser finishing a .crdownload) arrives
        # as a moved event; treat the destination as a new candidate.
        if event.is_directory:
            return
        dest = getattr(event, "dest_path", None)
        if not dest:
            return
        path = Path(str(dest))
        if should_ignore(path, self._settings):
            return
        self._queue.put(path)
