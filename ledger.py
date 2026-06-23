"""SQLite-backed move history.

The ledger gives the Janitor two things:

1. Idempotency - we fingerprint each file and skip anything we have already
   organized, so re-scans and duplicate watchdog events do not double-process.
2. Undo - every successful move is recorded with a ``batch_id`` so the most
   recent run can be reversed with the ``undo`` command.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

# Bytes read from the head of a file to build a quick content fingerprint.
_FINGERPRINT_CHUNK = 1 << 20  # 1 MiB

_SCHEMA = """
CREATE TABLE IF NOT EXISTS moves (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id     TEXT NOT NULL,
    fingerprint  TEXT NOT NULL,
    source_path  TEXT NOT NULL,
    dest_path    TEXT NOT NULL,
    category     TEXT NOT NULL,
    confidence   REAL NOT NULL,
    created_at   TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'moved'
);
CREATE INDEX IF NOT EXISTS idx_moves_fingerprint ON moves(fingerprint);
CREATE INDEX IF NOT EXISTS idx_moves_batch ON moves(batch_id);
"""


def compute_fingerprint(path: Path) -> str:
    """Return a fast content+size fingerprint for *path*.

    We hash the first chunk plus the file size rather than the whole file so
    large media files stay cheap to fingerprint while still being reliably
    distinguishable.
    """
    hasher = hashlib.sha256()
    size = path.stat().st_size
    hasher.update(str(size).encode("utf-8"))
    with path.open("rb") as handle:
        hasher.update(handle.read(_FINGERPRINT_CHUNK))
    return hasher.hexdigest()


@dataclass(frozen=True)
class MoveRecord:
    id: int
    batch_id: str
    fingerprint: str
    source_path: str
    dest_path: str
    category: str
    confidence: float
    created_at: str
    status: str


class Ledger:
    """Thread-safe wrapper around the sqlite move history."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()

    @staticmethod
    def new_batch_id() -> str:
        return datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S")

    def is_seen(self, fingerprint: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM moves WHERE fingerprint = ? AND status = 'moved' LIMIT 1",
                (fingerprint,),
            ).fetchone()
        return row is not None

    def record(
        self,
        *,
        batch_id: str,
        fingerprint: str,
        source_path: Path,
        dest_path: Path,
        category: str,
        confidence: float,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO moves
                    (batch_id, fingerprint, source_path, dest_path,
                     category, confidence, created_at, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'moved')
                """,
                (
                    batch_id,
                    fingerprint,
                    str(source_path),
                    str(dest_path),
                    category,
                    confidence,
                    datetime.now(tz=timezone.utc).isoformat(),
                ),
            )
            self._conn.commit()

    def latest_batch_id(self) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT batch_id FROM moves WHERE status = 'moved' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return row["batch_id"] if row else None

    def moves_in_batch(self, batch_id: str) -> list[MoveRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM moves WHERE batch_id = ? AND status = 'moved' "
                "ORDER BY id DESC",
                (batch_id,),
            ).fetchall()
        return [MoveRecord(**dict(row)) for row in rows]

    def mark_reverted(self, move_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE moves SET status = 'reverted' WHERE id = ?",
                (move_id,),
            )
            self._conn.commit()

    def counts_by_category(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT category, COUNT(*) AS n FROM moves WHERE status = 'moved' "
                "GROUP BY category ORDER BY n DESC"
            ).fetchall()
        return {row["category"]: row["n"] for row in rows}

    def total_moved(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM moves WHERE status = 'moved'"
            ).fetchone()
        return int(row["n"]) if row else 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()
