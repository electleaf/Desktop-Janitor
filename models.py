"""Pydantic data models shared across the Janitor pipeline.

``FilePayload`` is the structured metadata we build for each file and hand to the
classifier. ``Classification`` is the strict schema the LLM must return; its JSON
schema is passed to Ollama's ``format`` argument so the model is forced to emit
schema-valid output (no brittle regex parsing required).
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from config import CATEGORIES

# Build an Enum from the taxonomy in config so the two never drift apart. Using an
# Enum makes pydantic emit a JSON-schema ``enum`` constraint, which keeps the LLM
# locked to valid category names.
Category = Enum(  # type: ignore[misc]
    "Category",
    {name: name for name in CATEGORIES},
    type=str,
)


class FilePayload(BaseModel):
    """Metadata extracted from a file, used as the LLM prompt context."""

    filename: str
    extension: str
    mime_type: str | None = None
    size_bytes: int = 0
    modified_iso: str | None = None
    text_preview: str | None = Field(
        default=None,
        description="A short, safe text snippet from inside the file, if readable.",
    )

    def human_size(self) -> str:
        size = float(self.size_bytes)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024.0 or unit == "TB":
                return f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{size:.1f} TB"


class Classification(BaseModel):
    """The strict structured response we require from the LLM."""

    category: Category = Field(
        description="The single best top-level category for this file.",
    )
    subfolder: str = Field(
        default="",
        description=(
            "Optional short, clean nested subfolder name under the category "
            "(e.g. 'Taxes 2026'). Leave empty if no obvious subfolder applies."
        ),
    )
    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence between 0 and 1 that this classification is correct.",
    )
    reasoning: str = Field(
        default="",
        description="A one-sentence justification for the chosen category.",
    )

    @property
    def category_name(self) -> str:
        return self.category.value
