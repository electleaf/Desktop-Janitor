"""Builds a :class:`FilePayload` from a file on disk.

The extractor pulls cheap, safe signals: filename, extension, MIME type, size,
modified time, and - only for plain-text-ish documents and PDFs - a short text
preview. It never decodes binary content and degrades gracefully (returns the
metadata payload with ``text_preview=None``) on any read error.
"""

from __future__ import annotations

import logging
import mimetypes
from datetime import datetime, timezone
from pathlib import Path

from config import Settings
from models import FilePayload

logger = logging.getLogger(__name__)

# Extensions we will attempt to read a UTF-8 text preview from directly.
_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".log",
        ".json",
        ".yaml",
        ".yml",
        ".ini",
        ".cfg",
        ".rst",
    }
)


def _read_text_preview(path: Path, max_chars: int) -> str | None:
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            return handle.read(max_chars).strip() or None
    except OSError as exc:
        logger.debug("Could not read text preview from %s: %s", path, exc)
        return None


def _read_pdf_preview(path: Path, max_pages: int, max_chars: int) -> str | None:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError:
        logger.warning("pypdf not installed; skipping PDF text preview.")
        return None

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            # Try empty-password decrypt; if it fails we just skip the preview.
            try:
                if reader.decrypt("") == 0:  # 0 == failed
                    return None
            except Exception:  # noqa: BLE001 - pypdf raises a variety of errors
                return None

        chunks: list[str] = []
        for page in reader.pages[:max_pages]:
            try:
                chunks.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 - per-page extraction can fail
                continue
        text = "\n".join(chunks).strip()
        if not text:
            return None
        return text[:max_chars]
    except (PdfReadError, OSError, ValueError) as exc:
        logger.debug("Could not read PDF preview from %s: %s", path, exc)
        return None
    except Exception as exc:  # noqa: BLE001 - defensive: never crash the pipeline
        logger.debug("Unexpected PDF error for %s: %s", path, exc)
        return None


def extract(path: Path, settings: Settings) -> FilePayload:
    """Return a :class:`FilePayload` describing *path*."""
    extension = path.suffix.lower()
    mime_type, _ = mimetypes.guess_type(str(path))

    size_bytes = 0
    modified_iso: str | None = None
    try:
        stat = path.stat()
        size_bytes = stat.st_size
        modified_iso = datetime.fromtimestamp(
            stat.st_mtime, tz=timezone.utc
        ).isoformat()
    except OSError as exc:
        logger.debug("Could not stat %s: %s", path, exc)

    text_preview: str | None = None
    if extension in _TEXT_EXTENSIONS:
        text_preview = _read_text_preview(path, settings.preview_max_chars)
    elif extension == ".pdf":
        text_preview = _read_pdf_preview(
            path, settings.pdf_max_pages, settings.preview_max_chars
        )

    return FilePayload(
        filename=path.name,
        extension=extension,
        mime_type=mime_type,
        size_bytes=size_bytes,
        modified_iso=modified_iso,
        text_preview=text_preview,
    )
