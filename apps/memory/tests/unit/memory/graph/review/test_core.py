from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from beanie import PydanticObjectId
from bson import ObjectId
from hypothesis import given
from hypothesis import strategies as st

from tree.entities.memory import MemoryEntry, NodeType
from tree.memory.graph.review.core import (
    _decide_winner,
    find_pending_duplicates,
    review_duplicate,
)
from tree.memory.graph.review.types import ReviewDecision

_NOW = datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC)
_ROWS = st.fixed_dictionaries(
    {"_id": st.sampled_from(["person:a", "person:b", "person:c"])},
    optional={
        "created_at": st.sampled_from([_NOW, _NOW + timedelta(days=1)]),
        "confidence": st.sampled_from([0.5, 0.9]),
    },
)


@pytest.mark.parametrize(
    ("winner", "loser"),
    [
        (
            {"_id": "b", "created_at": _NOW - timedelta(days=2), "confidence": 0.5},
            {"_id": "a", "created_at": _NOW, "confidence": 0.99},
        ),
        (
            {"_id": "b", "created_at": _NOW, "confidence": 0.9},
            {"_id": "a", "created_at": _NOW, "confidence": 0.5},
        ),
        (
            {"_id": "a", "created_at": _NOW, "confidence": 0.8},
            {"_id": "b", "created_at": _NOW, "confidence": 0.8},
        ),
        ({"_id": "b", "confidence": 0.7}, {"_id": "a", "confidence": 0.4}),
    ],
    ids=["older", "more-confident", "smaller-id", "undated-more-confident"],
)
def test_the_winner_is_older_then_more_confident_then_smaller_id(
    winner: dict[str, Any], loser: dict[str, Any]
) -> None:
    assert _decide_winner(loser, winner) == (winner, loser)


@given(a=_ROWS, b=_ROWS)
def test_the_winner_does_not_depend_on_argument_order(
    a: dict[str, Any], b: dict[str, Any]
) -> None:
    if a["_id"] != b["_id"]:
        assert _decide_winner(a, b) == _decide_winner(b, a)


@pytest.mark.parametrize("limit", [0, -5])
async def test_a_non_positive_limit_never_queries(limit: int) -> None:
    database = MagicMock()

    assert (
        await find_pending_duplicates(database, user_id=PydanticObjectId(), limit=limit)
        == []
    )
    assert database.mock_calls == []


@pytest.mark.parametrize("loser_source_count", [0, 1, 2])
async def test_a_confirmed_merge_hands_the_losers_sources_to_the_winner(
    loser_source_count: int,
) -> None:
    collection = MemoryEntry.get_pymongo_collection()
    user_id = PydanticObjectId()
    winner_id, loser_id = f"{user_id}:person:alice", f"{user_id}:person:alyce"
    winner_source = ObjectId()
    loser_sources = [ObjectId() for _ in range(loser_source_count)]
    await collection.insert_many(
        [
            {
                "_id": node_id,
                "user_id": user_id,
                "kind": "node",
                "type": NodeType.PERSON.value,
                "name": name,
                "sources": sources,
                "created_at": created_at,
            }
            for node_id, name, sources, created_at in (
                (winner_id, "alice", [winner_source], _NOW - timedelta(days=1)),
                (loser_id, "alyce", loser_sources, _NOW),
            )
        ]
        + [
            {
                "_id": f"{loser_id}|same_as|{winner_id}",
                "user_id": user_id,
                "kind": "edge",
                "type": "same_as",
                "source_node_id": loser_id,
                "target_node_id": winner_id,
                "properties": {"status": "pending"},
            }
        ]
    )

    result = await review_duplicate(
        collection.database,
        user_id=user_id,
        source_node_id=winner_id,
        target_node_id=loser_id,
        decision=ReviewDecision.CONFIRM,
        reviewed_by="tester",
    )

    assert (result.winner_node_id, result.loser_node_id) == (winner_id, loser_id)
    winner = await collection.find_one({"_id": winner_id})
    assert set(winner["sources"]) == {winner_source, *loser_sources}
    assert winner["aliases"] == ["alyce"]
