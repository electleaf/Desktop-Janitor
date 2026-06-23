"""The classification engine: turns a :class:`FilePayload` into a validated
:class:`Classification` using a local Ollama model with structured JSON output.

We pass ``Classification.model_json_schema()`` to Ollama's ``format`` argument so
the model is forced to return schema-valid JSON. Any failure (model down, bad
JSON, validation error) degrades to a safe low-confidence ``Misc`` result, which
the pipeline routes to the ``_Unsorted`` review folder.
"""

from __future__ import annotations

import json
import logging

from config import CATEGORIES, Settings
from models import Category, Classification, FilePayload

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (
    "You are a meticulous file-organizing assistant. Given metadata about a "
    "single file, choose the SINGLE best category for it from the allowed list. "
    "You never rename files; you only categorize them. Base your decision on the "
    "filename, extension, MIME type, and any text preview. Respond ONLY with JSON "
    "matching the requested schema. Pick a concise 'subfolder' only when there is "
    "a clear grouping (e.g. a project name, vendor, or year); otherwise leave it "
    "empty. Set 'confidence' honestly: low when the signal is weak."
)


def _build_user_prompt(payload: FilePayload) -> str:
    taxonomy = "\n".join(f"- {name}: {desc}" for name, desc in CATEGORIES.items())
    preview = payload.text_preview or "(no readable text preview)"
    # Keep the preview bounded even if upstream limits change.
    preview = preview[:4000]
    return (
        "Allowed categories:\n"
        f"{taxonomy}\n\n"
        "File metadata:\n"
        f"- filename: {payload.filename}\n"
        f"- extension: {payload.extension or '(none)'}\n"
        f"- mime_type: {payload.mime_type or '(unknown)'}\n"
        f"- size: {payload.human_size()}\n"
        f"- modified: {payload.modified_iso or '(unknown)'}\n\n"
        "Text preview (may be empty or partial):\n"
        f"\"\"\"\n{preview}\n\"\"\"\n"
    )


def _fallback(reason: str) -> Classification:
    return Classification(
        category=Category("Misc"),
        subfolder="",
        confidence=0.0,
        reasoning=reason,
    )


class Classifier:
    """Wraps an Ollama client and produces :class:`Classification` results."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._schema = Classification.model_json_schema()
        # Imported lazily so the rest of the app (e.g. --help) works even if the
        # ollama package or server is unavailable.
        from ollama import Client

        self._client = Client(host=settings.ollama_host)

    def classify(self, payload: FilePayload) -> Classification:
        try:
            response = self._client.chat(
                model=self._settings.ollama_model,
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": _build_user_prompt(payload)},
                ],
                format=self._schema,
                options={"temperature": 0.0},
            )
        except Exception as exc:  # noqa: BLE001 - network/model errors are expected
            logger.error("Ollama request failed for %s: %s", payload.filename, exc)
            return _fallback(f"Ollama request failed: {exc}")

        content = (response.get("message") or {}).get("content", "")
        if not content:
            logger.error("Empty response from Ollama for %s", payload.filename)
            return _fallback("Empty model response.")

        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            logger.error("Invalid JSON from model for %s: %s", payload.filename, exc)
            return _fallback("Model returned invalid JSON.")

        try:
            return Classification.model_validate(data)
        except Exception as exc:  # noqa: BLE001 - pydantic ValidationError + edge cases
            logger.error(
                "Classification failed validation for %s: %s", payload.filename, exc
            )
            return _fallback("Model output failed schema validation.")

    def health_check(self) -> tuple[bool, str]:
        """Return (ok, message) describing connectivity to the Ollama server."""
        try:
            models = self._client.list().get("models", [])
            names = {m.get("model") or m.get("name") for m in models}
            if self._settings.ollama_model not in names:
                return (
                    False,
                    f"Model '{self._settings.ollama_model}' not found. "
                    f"Run: ollama pull {self._settings.ollama_model}",
                )
            return True, "Ollama reachable and model available."
        except Exception as exc:  # noqa: BLE001
            return False, f"Cannot reach Ollama at {self._settings.ollama_host}: {exc}"
