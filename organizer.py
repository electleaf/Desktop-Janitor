"""File-system execution layer: decide a destination and move the file there.

Rules enforced here:
- Files are NEVER renamed. The original filename is preserved on move. The only
  exception is appending a numeric suffix (e.g. ``report (1).pdf``) when the
  destination already contains a different file with the same name, so we never
  overwrite.
- Low-confidence classifications are routed to the ``_Unsorted`` review folder.
- Destination directories are created on demand.
- Moves are retried on Windows ``PermissionError`` (file still locked by the app
  that created it, e.g. a browser or antivirus scan).
"""

from __future__ import annotations

import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from config import Settings
from models import Classification

logger = logging.getLogger(__name__)

# Characters not allowed in Windows path components, plus control chars.
_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass(frozen=True)
class OrganizeResult:
    source: Path
    destination: Path
    category: str
    moved: bool
    routed_to_unsorted: bool
    dry_run: bool
    message: str = ""


def _sanitize_component(name: str) -> str:
    """Make an LLM-suggested folder name safe to use as a single path segment."""
    cleaned = _INVALID_PATH_CHARS.sub("", name).strip().strip(". ")
    # Collapse whitespace and cap length to keep paths sane.
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:64]


def _unique_destination(target_dir: Path, filename: str) -> Path:
    """Return a path inside *target_dir* for *filename* that does not collide.

    Preserves the original name unless it already exists, in which case a
    `` (n)`` suffix is inserted before the extension.
    """
    candidate = target_dir / filename
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        candidate = target_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def plan_destination(
    source: Path, classification: Classification, settings: Settings
) -> tuple[Path, bool]:
    """Compute the destination directory for *source*.

    Returns ``(destination_dir, routed_to_unsorted)``. Does not touch disk.
    """
    if classification.confidence < settings.confidence_threshold:
        return settings.unsorted_dir, True

    target = settings.output_dir / classification.category_name
    subfolder = _sanitize_component(classification.subfolder)
    if subfolder:
        target = target / subfolder
    return target, False


def organize(
    source: Path,
    classification: Classification,
    settings: Settings,
    *,
    dry_run: bool = False,
) -> OrganizeResult:
    """Move *source* into its computed destination folder."""
    target_dir, to_unsorted = plan_destination(source, classification, settings)
    destination = _unique_destination(target_dir, source.name)

    if dry_run:
        return OrganizeResult(
            source=source,
            destination=destination,
            category=classification.category_name,
            moved=False,
            routed_to_unsorted=to_unsorted,
            dry_run=True,
            message="dry-run: no changes made",
        )

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.error("Could not create %s: %s", target_dir, exc)
        return OrganizeResult(
            source=source,
            destination=destination,
            category=classification.category_name,
            moved=False,
            routed_to_unsorted=to_unsorted,
            dry_run=False,
            message=f"failed to create destination: {exc}",
        )

    # Recompute the unique name right before moving to minimize race windows.
    destination = _unique_destination(target_dir, source.name)

    last_error: Exception | None = None
    for attempt in range(1, settings.move_retries + 1):
        try:
            shutil.move(str(source), str(destination))
            logger.info("Moved %s -> %s", source, destination)
            return OrganizeResult(
                source=source,
                destination=destination,
                category=classification.category_name,
                moved=True,
                routed_to_unsorted=to_unsorted,
                dry_run=False,
            )
        except PermissionError as exc:
            last_error = exc
            logger.warning(
                "Move blocked (attempt %d/%d) for %s: %s",
                attempt,
                settings.move_retries,
                source,
                exc,
            )
            time.sleep(settings.move_retry_delay)
        except (FileNotFoundError, OSError) as exc:
            last_error = exc
            logger.error("Move failed for %s: %s", source, exc)
            break

    return OrganizeResult(
        source=source,
        destination=destination,
        category=classification.category_name,
        moved=False,
        routed_to_unsorted=to_unsorted,
        dry_run=False,
        message=f"move failed: {last_error}",
    )
