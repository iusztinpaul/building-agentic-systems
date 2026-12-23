"""Audit collections for what the extraction validator drops.

A high drop count for one field points at an ambiguous prompt rule.
"""

from __future__ import annotations

from typing import Any

from beanie import Document as BeanieDocument
from beanie import PydanticObjectId
from pydantic import AwareDatetime, Field
from pymongo import IndexModel

from tree.entities.memory import ExtractorInfo


_MAX_RAW_ROW_BYTES = 4_096
_MAX_RAW_VALUE_BYTES = 1_024


def _truncate_for_audit(value: Any, max_bytes: int) -> Any:
    """Return ``value``, or a cut string when its ``repr`` exceeds ``max_bytes``.

    The cap keeps one malformed LLM emission from filling the audit
    collection and limits the personal data that it can hold.
    """

    try:
        text = repr(value)
    except Exception:  # noqa: BLE001
        return "<unrepresentable>"
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return value
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return f"{truncated!s}…<truncated:{len(encoded)}B>"


class ExtractionRejection(BeanieDocument):
    """A row from the LLM that the envelope validator dropped."""

    user_id: PydanticObjectId = Field(
        description="Tenant whose extraction surfaced the rejection.",
    )
    chunk_id: str | None = Field(
        default=None,
        description="ID of the chunk the row came from, when known.",
    )
    document_id: PydanticObjectId | None = Field(
        default=None,
        description="ID of the parent document, when known.",
    )
    timestamp: AwareDatetime = Field(
        description="UTC wall-time the rejection was recorded.",
    )
    rejected_at_stage: str = Field(
        default="envelope",
        description="Pipeline stage that dropped the row (typically 'envelope').",
    )
    rejection_reason: str = Field(
        description=(
            "Short structured reason, e.g. 'unknown_type', 'disallowed_pair', "
            "'missing_name', 'missing_subtype', 'unknown_semantic', "
            "'fact_endpoint_disallowed'."
        ),
    )
    raw_row: dict[str, Any] = Field(
        default_factory=dict,
        description="Raw LLM-emitted payload, truncated to ~4KB for safety.",
    )
    extractor: ExtractorInfo | None = Field(
        default=None,
        description="Provenance of the extractor that emitted the row.",
    )

    class Settings:
        name = "extraction_rejections"
        indexes = [
            IndexModel(
                [("user_id", 1), ("timestamp", -1)],
                name="user_timestamp_desc",
            ),
            IndexModel(
                [("user_id", 1), ("rejection_reason", 1)],
                name="user_reason",
            ),
        ]


class ExtractionDroppedField(BeanieDocument):
    """A property that the field validator dropped from a row it kept.

    There is one document per dropped field.
    """

    user_id: PydanticObjectId = Field(
        description="Tenant whose extraction surfaced the dropped field.",
    )
    chunk_id: str | None = Field(
        default=None,
        description="ID of the chunk the row came from, when known.",
    )
    document_id: PydanticObjectId | None = Field(
        default=None,
        description="ID of the parent document, when known.",
    )
    timestamp: AwareDatetime = Field(
        description="UTC wall-time the drop was recorded.",
    )
    row_type: str = Field(
        description="Parent type of the row that hosted the bad field (e.g. 'person', 'related_to').",
    )
    row_subtype: str | None = Field(
        default=None,
        description="Subtype of the row, when set.",
    )
    semantic_type: str | None = Field(
        default=None,
        description="``semantic_type`` of the row when it was a ``related_to`` edge.",
    )
    dropped_field: str = Field(
        description="Name of the property dropped by the validator.",
    )
    raw_value: Any = Field(
        default=None,
        description="Raw value the LLM emitted for the dropped field, truncated to ~1KB.",
    )
    reason: str = Field(
        description=(
            "Short structured reason, e.g. 'unknown_field' or a Pydantic "
            "validation message."
        ),
    )
    extractor: ExtractorInfo | None = Field(
        default=None,
        description="Provenance of the extractor that emitted the row.",
    )

    class Settings:
        name = "extraction_dropped_fields"
        indexes = [
            IndexModel(
                [("user_id", 1), ("row_type", 1), ("dropped_field", 1)],
                name="user_type_field",
            ),
            IndexModel(
                [("user_id", 1), ("timestamp", -1)],
                name="user_timestamp_desc",
            ),
        ]


def truncate_raw_row(value: dict[str, Any]) -> dict[str, Any]:
    """Cap each value of a raw row.

    The keys stay, so a reader of the audit sees which ones were present.
    """

    return {k: _truncate_for_audit(v, _MAX_RAW_ROW_BYTES) for k, v in value.items()}


def truncate_raw_value(value: Any) -> Any:
    return _truncate_for_audit(value, _MAX_RAW_VALUE_BYTES)
