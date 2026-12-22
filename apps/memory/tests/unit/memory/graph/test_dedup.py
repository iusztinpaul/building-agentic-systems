from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId

from tree.entities.memory import NodeType
from tree.memory.graph.dedup import (
    DeduplicationConfig,
    DeduplicationResult,
    dedupe_entity,
)


@pytest.mark.parametrize(
    ("invalid", "blamed_field"),
    [
        ({"auto_merge_threshold": 1.5}, "auto_merge_threshold"),
        (
            {"auto_merge_threshold": -0.1, "flag_threshold": -0.2},
            "auto_merge_threshold",
        ),
        ({"auto_merge_threshold": 0.5, "flag_threshold": 0.8}, "strictly greater"),
        ({"auto_merge_threshold": 0.85, "flag_threshold": 0.85}, "strictly greater"),
        ({"flag_threshold": 1.2}, "flag_threshold"),
        ({"fuzzy_threshold": 2.0}, "fuzzy_threshold"),
        ({"max_candidates": 0}, "max_candidates"),
    ],
)
def test_inconsistent_config_is_rejected(
    invalid: dict[str, float], blamed_field: str
) -> None:
    with pytest.raises(ValueError, match=blamed_field):
        DeduplicationConfig(**invalid)


async def _dedupe(collection: MagicMock, *, enabled: bool) -> DeduplicationResult:
    return await dedupe_entity(
        database={"memory": collection},
        user_id=PydanticObjectId(),
        name="alice",
        entity_type=NodeType.PERSON,
        embedding=[0.1, 0.2, 0.3],
        config=DeduplicationConfig(enabled=enabled),
    )


async def test_disabled_dedup_never_touches_the_database() -> None:
    collection = MagicMock()

    result = await _dedupe(collection, enabled=False)

    assert result.action == "none"
    assert collection.mock_calls == []


async def test_deciding_on_a_duplicate_writes_nothing() -> None:
    async def hits() -> AsyncIterator[dict[str, object]]:
        yield {"_id": "a", "name": "alice", "similarity_score": 1.0}

    collection = MagicMock(aggregate=AsyncMock(return_value=hits()))

    result = await _dedupe(collection, enabled=True)

    assert (result.action, result.matched_node_id) == ("merged", "a")
    assert [name for name, _, _ in collection.method_calls] == ["aggregate"]
