"""The ``graph_files`` collection: one row per **Graph file**.

The bytes live in MongoDB because Horizon gives neither instance affinity
nor a durable filesystem. A plain document is enough, as the largest gzip
(about 2.4 MB) is far under the 16 MB BSON limit.
"""

from __future__ import annotations

from datetime import UTC, datetime

from beanie import Document as BeanieDocument
from beanie import PydanticObjectId
from pydantic import Field, field_validator
from pymongo import IndexModel

from tree.config.app_config import app_config

GRAPH_FILES_COLLECTION = "graph_files"

GRAPH_FILE_TTL_INDEX = "created_at_ttl"


def graph_file_indexes(ttl_seconds: int) -> list[IndexModel]:
    return [
        IndexModel(
            [("created_at", 1)],
            expireAfterSeconds=ttl_seconds,
            name=GRAPH_FILE_TTL_INDEX,
        ),
        IndexModel(
            [("name", 1), ("user_id", 1)],
            unique=True,
            name="name_user_id_unique",
        ),
    ]


class GraphFile(BeanieDocument):
    """The gzipped HTML of one rendered graph."""

    user_id: PydanticObjectId = Field(
        description="Tenant scope: only this user can read the row.",
    )
    name: str = Field(
        description=(
            "The Graph download URI tail, '<token>.html.gz', where the token is "
            "secrets.token_urlsafe(16) — unique by construction."
        ),
    )
    html_gz: bytes = Field(
        description="The gzip of the self-contained graph HTML (BSON binary).",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="When the row was written. Timezone-aware; the TTL counts from it.",
    )

    @field_validator("created_at", mode="after")
    @classmethod
    def _require_tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError(
                f"created_at must be timezone-aware (UTC); got naive datetime {value!r}"
            )
        return value

    class Settings:
        name = GRAPH_FILES_COLLECTION
        indexes = graph_file_indexes(app_config.mcp.graph_file_ttl_seconds)
