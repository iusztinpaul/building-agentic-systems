"""``KGQuery`` is a tenant-locked reader: no argument may reach another user's rows."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from beanie import PydanticObjectId

from tree.entities.memory import EdgeType, MemoryEntry, NodeType
from tree.memory.graph.kgquery import KGQuery

_NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def _node(user_id: PydanticObjectId, name: str, **properties: Any) -> MemoryEntry:
    return await MemoryEntry(
        id=f"{user_id}:person:{name}",
        user_id=user_id,
        kind="node",
        type=NodeType.PERSON,
        name=name,
        properties=properties,
        created_at=_NOW,
        updated_at=_NOW,
    ).insert()


async def _edge(
    user_id: PydanticObjectId, source: str, target: str, edge_type: EdgeType
) -> MemoryEntry:
    return await MemoryEntry(
        id=f"{user_id}:{source}>{target}",
        user_id=user_id,
        kind="edge",
        type=edge_type,
        source_node_id=source,
        source_type=(
            NodeType.CHUNK if edge_type is EdgeType.MENTIONS else NodeType.PERSON
        ),
        target_node_id=target,
        target_type=NodeType.PERSON,
        created_at=_NOW,
        updated_at=_NOW,
    ).insert()


def test_a_missing_user_id_is_rejected() -> None:
    with pytest.raises(ValueError):
        KGQuery(None)


async def test_node_reads_never_leave_the_tenant() -> None:
    user, other = PydanticObjectId(), PydanticObjectId()
    mine = await _node(user, "alice", is_active_user=True)
    theirs = await _node(other, "alice", is_active_user=True)
    query = KGQuery(user)

    by_name = await query.find_nodes(type=NodeType.PERSON, name="alice")
    smuggled = await query.find_nodes(filter={"user_id": other})
    self_person = await query.find_self_person()

    assert [row.id for row in by_name] == [mine.id]
    assert [row.id for row in smuggled] == [mine.id]
    assert self_person is not None and self_person.id == mine.id
    assert await query.find_node_by_id(mine.id) is not None
    assert await query.find_node_by_id(theirs.id) is None


async def test_caller_filter_narrows_the_nodes() -> None:
    user = PydanticObjectId()
    await _node(user, "alice")
    me = await _node(user, "paul", is_active_user=True)

    rows = await KGQuery(user).find_nodes(filter={"properties.is_active_user": True})

    assert [row.id for row in rows] == [me.id]


async def test_edge_reads_never_leave_the_tenant() -> None:
    user, other = PydanticObjectId(), PydanticObjectId()
    mine = await _edge(user, "a", "b", EdgeType.SAME_AS)
    await _edge(other, "a", "b", EdgeType.SAME_AS)

    edges = await KGQuery(user).find_edges(
        type=EdgeType.SAME_AS, filter={"user_id": other}
    )
    neighbors = await KGQuery(user).find_neighbors("a")

    assert [edge.id for edge in edges] == [mine.id]
    assert [edge.id for edge in neighbors] == [mine.id]


@pytest.mark.parametrize(
    ("max_hops", "edge_types", "expected"),
    [
        (0, None, []),
        (1, None, ["a>b"]),
        (2, None, ["a>b", "c>b"]),
        (2, [EdgeType.SAME_AS], ["a>b"]),
    ],
)
async def test_neighbors_are_limited_by_hops_and_edge_type(
    max_hops: int, edge_types: list[EdgeType] | None, expected: list[str]
) -> None:
    user = PydanticObjectId()
    await _edge(user, "a", "b", EdgeType.SAME_AS)
    await _edge(user, "c", "b", EdgeType.MENTIONS)

    edges = await KGQuery(user).find_neighbors(
        "a", edge_types=edge_types, max_hops=max_hops
    )

    assert [edge.id.removeprefix(f"{user}:") for edge in edges] == expected
