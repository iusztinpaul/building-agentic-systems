"""Read and write the watermark of the dream consolidation pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId

from tree.entities.meta_state import (
    KnowledgeGraphMetaState,
    build_meta_state_id,
)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_META_STATE_COLLECTION = "knowledge_graph_meta_state"


async def load_watermark(
    *,
    database: Any,
    user_id: PydanticObjectId,
    job: str = "dream",
) -> KnowledgeGraphMetaState:
    """Load the watermark of ``(user_id, job)``.

    A job that never ran gets an unsaved watermark at ``EPOCH``, so its
    first run sweeps every node.
    """

    meta_state_id = build_meta_state_id(user_id, job)
    collection = database[_META_STATE_COLLECTION]

    raw = await collection.find_one({"_id": meta_state_id})
    if raw is None:
        now = datetime.now(UTC)
        return KnowledgeGraphMetaState(
            id=meta_state_id,
            user_id=user_id,
            job=job,
            last_run_at=EPOCH,
            last_run_id=None,
            last_stats={},
            updated_at=now,
        )

    return KnowledgeGraphMetaState.model_validate(raw)


async def record_dream_run(
    *,
    database: Any,
    user_id: PydanticObjectId,
    job: str = "dream",
    run_start: datetime,
    last_run_id: str | None,
    last_stats: dict[str, Any],
) -> None:
    """Upsert the watermark after a successful run.

    ``run_start`` is the time captured before any processing. Nodes written
    during the run are then swept again by the next run instead of being
    missed.

    The upsert bypasses the validator of ``KnowledgeGraphMetaState``, so a
    naive ``run_start`` is rejected here.
    """

    if run_start.tzinfo is None:
        raise ValueError(
            f"run_start must be timezone-aware (UTC); got naive datetime {run_start!r}"
        )

    meta_state_id = build_meta_state_id(user_id, job)
    now = datetime.now(UTC)
    collection = database[_META_STATE_COLLECTION]

    await collection.update_one(
        {"_id": meta_state_id},
        {
            "$set": {
                "user_id": user_id,
                "job": job,
                "last_run_at": run_start,
                "last_run_id": last_run_id,
                "last_stats": last_stats,
                "updated_at": now,
            },
        },
        upsert=True,
    )
