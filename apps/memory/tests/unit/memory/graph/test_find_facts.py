from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.entities.memory import MemoryEntry, NodeType
from tree.memory.graph.kgquery import KGQuery

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def _fact(user_id: PydanticObjectId, *triple: str) -> None:
    await MemoryEntry(
        id=f"{user_id}:fact:{'-'.join(triple)}",
        user_id=user_id,
        kind="node",
        type=NodeType.FACT,
        name="-".join(triple),
        properties=dict(zip(("subject", "predicate", "object"), triple, strict=True)),
        created_at=_NOW,
        updated_at=_NOW,
    ).insert()


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, {"earth-orbits-sun", "moon-orbits-earth", "earth-is-round"}),
        ({"subject": "earth"}, {"earth-orbits-sun", "earth-is-round"}),
        ({"predicate": "orbits"}, {"earth-orbits-sun", "moon-orbits-earth"}),
        ({"object": "sun"}, {"earth-orbits-sun"}),
        ({"subject": "earth", "object": "earth"}, set()),
    ],
)
async def test_find_facts_matches_the_given_slots_of_one_user(
    filters: dict[str, str], expected: set[str]
) -> None:
    user = PydanticObjectId()
    await _fact(user, "earth", "orbits", "sun")
    await _fact(user, "moon", "orbits", "earth")
    await _fact(user, "earth", "is", "round")
    await _fact(PydanticObjectId(), "earth", "orbits", "sun")

    rows = await KGQuery(user).find_facts(**filters)

    assert {row.name for row in rows} == expected
    assert {row.user_id for row in rows} <= {user}


def _patch_aggregate(mocker: MockerFixture, aggregate: AsyncMock) -> None:
    mocker.patch.object(
        MemoryEntry,
        "get_pymongo_collection",
        return_value=MagicMock(aggregate=aggregate),
    )


async def test_similarity_search_is_scoped_to_the_facts_of_one_user(
    mocker: MockerFixture,
) -> None:
    user = PydanticObjectId()
    cursor = MagicMock(to_list=AsyncMock(return_value=[]))
    aggregate = AsyncMock(return_value=cursor)
    _patch_aggregate(mocker, aggregate)

    await KGQuery(user).find_facts_by_similarity([0.1] * 8, k=3)

    search = aggregate.call_args.args[0][0]["$vectorSearch"]
    assert search["filter"] == {"user_id": user, "kind": "node", "type": "fact"}
    assert search["limit"] == 3
    assert search["numCandidates"] >= 3


async def test_similarity_search_is_empty_when_mongot_is_down(
    mocker: MockerFixture,
) -> None:
    _patch_aggregate(mocker, AsyncMock(side_effect=RuntimeError("unreachable")))

    rows = await KGQuery(PydanticObjectId()).find_facts_by_similarity([0.0] * 8)

    assert rows == []
