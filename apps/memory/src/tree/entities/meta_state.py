"""The watermark that lets an incremental job skip nodes it already processed."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from beanie import Document as BeanieDocument
from beanie import PydanticObjectId
from pydantic import Field, field_validator
from pymongo import IndexModel


def build_meta_state_id(user_id: PydanticObjectId, job: str) -> str:
    return f"{user_id}:{job}"


class KnowledgeGraphMetaState(BeanieDocument):
    """The watermark of one job for one user.

    ``last_run_at`` is the start of the run and not its end. The next run then
    examines a node that arrived during the run again instead of missing it.
    """

    id: str
    user_id: PydanticObjectId

    job: str

    last_run_at: datetime

    last_run_id: str | None = None

    last_stats: dict[str, Any] = Field(default_factory=dict)

    updated_at: datetime

    @field_validator("last_run_at", "updated_at", mode="after")
    @classmethod
    def _require_tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError(
                "last_run_at / updated_at must be timezone-aware (UTC); "
                f"got naive datetime {value!r}"
            )
        return value

    class Settings:
        name = "knowledge_graph_meta_state"
        indexes = [
            IndexModel(
                [("user_id", 1), ("job", 1)],
                name="user_job",
            ),
        ]
