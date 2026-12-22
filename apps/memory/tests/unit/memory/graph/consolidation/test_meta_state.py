from __future__ import annotations

from datetime import UTC, datetime

import pytest
from beanie import PydanticObjectId

from tree.entities.memory import MemoryEntry
from tree.memory.graph.consolidation.meta_state import (
    EPOCH,
    load_watermark,
    record_dream_run,
)

_RUN_START = datetime(2026, 9, 5, 4, 0, tzinfo=UTC)


async def test_a_user_that_never_ran_sweeps_from_the_epoch() -> None:
    database = MemoryEntry.get_pymongo_collection().database
    user_id = PydanticObjectId()

    watermark = await load_watermark(database=database, user_id=user_id)

    assert watermark.last_run_at == EPOCH
    persisted = await database["knowledge_graph_meta_state"].count_documents(
        {"user_id": user_id}
    )
    assert persisted == 0


async def test_a_recorded_run_moves_only_its_own_users_watermark() -> None:
    """The watermark is the run's start, so rows written mid-run are swept again."""

    database = MemoryEntry.get_pymongo_collection().database
    user_id, other_user = PydanticObjectId(), PydanticObjectId()

    for merged in (1, 3):
        await record_dream_run(
            database=database,
            user_id=user_id,
            run_start=_RUN_START,
            last_run_id=f"run-{merged}",
            last_stats={"merged": merged},
        )

    watermark = await load_watermark(database=database, user_id=user_id)
    assert watermark.last_run_at == _RUN_START
    assert (watermark.last_run_id, watermark.last_stats) == ("run-3", {"merged": 3})
    assert watermark.updated_at > _RUN_START
    other = await load_watermark(database=database, user_id=other_user)
    assert other.last_run_at == EPOCH


async def test_a_naive_run_start_is_rejected_before_the_write() -> None:
    database = MemoryEntry.get_pymongo_collection().database
    user_id = PydanticObjectId()

    with pytest.raises(ValueError, match="timezone-aware"):
        await record_dream_run(
            database=database,
            user_id=user_id,
            run_start=datetime(2026, 9, 5, 4, 0),
            last_run_id=None,
            last_stats={},
        )

    watermark = await load_watermark(database=database, user_id=user_id)
    assert watermark.last_run_at == EPOCH
