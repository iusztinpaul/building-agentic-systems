from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tree.entities.memory import MemoryEntry, NodeType, from_stored_vector
from tree.memory.graph.add_entity import add_entity
from tree.memory.graph.dedup import (
    DeduplicationConfig,
    DeduplicationResult,
    MergeStrategy,
)
from tree.memory.graph.resolution.types import ResolvedEntity
from tree.memory.pipeline import _CachedSingleEmbedding
from tree.memory.rag.cleaning import strip_invalid_chars
from tree.memory.rag.embedding_text import prospective_entity_embedding_text
from tree.memory.rag.indexing import node_embedding_text
from tree.models.base import EmbeddingRole

_VECTOR = [0.25, 0.5, 0.75]


class _RecordingEmbeddingModel:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], EmbeddingRole | None]] = []

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        self.calls.append((texts, input_type))
        return [_VECTOR for _ in texts]


def _resolver(canonical_name: str = "canonical") -> Any:
    return MagicMock(
        resolve=AsyncMock(
            return_value=ResolvedEntity(
                original_name="raw",
                canonical_name=canonical_name,
                entity_type=NodeType.PERSON,
                confidence=0.9,
                match_type="exact",
            )
        )
    )


def _patch_dedupe(
    mocker: MockerFixture, action: str = "none", matched_id: str | None = None
) -> AsyncMock:
    return mocker.patch(
        "tree.memory.graph.add_entity.dedupe_entity",
        new=AsyncMock(
            side_effect=lambda **_: DeduplicationResult(
                action=action,  # type: ignore[arg-type]
                matched_node_id=matched_id,
                similarity_score=0.9 if matched_id else 0.0,
                match_type="embedding" if matched_id else None,
            )
        ),
    )


async def _add(
    user_id: PydanticObjectId, name: str = "Alice", **overrides: Any
) -> tuple[str, ResolvedEntity, DeduplicationResult]:
    arguments: dict[str, Any] = {
        "embedding_model": _RecordingEmbeddingModel(),
        "resolver": _resolver(),
        "entity_type": NodeType.PERSON,
        "properties": {},
        "source_id": PydanticObjectId(),
        "dedup_config": DeduplicationConfig(),
        **overrides,
    }
    return await add_entity(
        database=MemoryEntry.get_pymongo_collection().database,
        user_id=user_id,
        name=name,
        **arguments,
    )


async def _rows(user_id: PydanticObjectId) -> dict[str, dict[str, Any]]:
    cursor = MemoryEntry.get_pymongo_collection().find({"user_id": user_id})
    return {row["_id"]: row async for row in cursor}


async def _insert_canonical(
    user_id: PydanticObjectId, sources: Sequence[PydanticObjectId]
) -> str:
    node_id = f"{user_id}:person:canonical"
    await MemoryEntry.get_pymongo_collection().insert_one(
        {
            "_id": node_id,
            "user_id": user_id,
            "kind": "node",
            "type": NodeType.PERSON.value,
            "name": "canonical",
            "aliases": [],
            "sources": list(sources),
            "properties": {"bio": "short", "tags": ["a"], "age": 30},
        }
    )
    return node_id


@pytest.mark.parametrize(
    ("name", "properties", "blamed"),
    [
        ("   ", {}, "non-empty"),
        ("alice", {"confidence": 1.5}, "confidence"),
        ("alice", {"confidence": -0.1}, "confidence"),
    ],
)
async def test_invalid_input_is_rejected_before_any_write(
    mocker: MockerFixture, name: str, properties: dict[str, Any], blamed: str
) -> None:
    _patch_dedupe(mocker)
    user_id = PydanticObjectId()

    with pytest.raises(ValueError, match=blamed):
        await _add(user_id, name, properties=properties)

    assert await _rows(user_id) == {}


@pytest.mark.parametrize("action", ["none", "merged"])
async def test_a_string_source_is_rejected_before_any_write(
    mocker: MockerFixture, action: str
) -> None:
    """Mongo never matches an ObjectId against its hex string."""

    user_id = PydanticObjectId()
    canonical_id = await _insert_canonical(user_id, [])
    _patch_dedupe(mocker, action, canonical_id if action == "merged" else None)
    before = await _rows(user_id)

    with pytest.raises(TypeError, match="ObjectIds only"):
        await _add(user_id, source_id=str(PydanticObjectId()))

    assert await _rows(user_id) == before


@pytest.mark.parametrize(
    ("overrides", "resolver_calls"),
    [
        ({"resolve": False, "deduplicate": False}, 0),
        ({"dedup_config": DeduplicationConfig(enabled=False)}, 1),
    ],
    ids=["plain-upsert", "dedup-disabled"],
)
async def test_an_entity_is_written_without_dedup_or_embedding(
    mocker: MockerFixture, overrides: dict[str, Any], resolver_calls: int
) -> None:
    dedupe = _patch_dedupe(mocker)
    resolver, model = _resolver(), _RecordingEmbeddingModel()
    user_id, source_id = PydanticObjectId(), PydanticObjectId()

    node_id, _, dedup = await _add(
        user_id,
        resolver=resolver,
        embedding_model=model,
        source_id=source_id,
        **overrides,
    )

    rows = await _rows(user_id)
    assert rows.keys() == {node_id} == {f"{user_id}:person:alice"}
    assert rows[node_id]["sources"] == [source_id]
    assert "embedding" not in rows[node_id]
    assert dedup.action == "none"
    assert resolver.resolve.await_count == resolver_calls
    assert (dedupe.await_count, model.calls) == (0, [])


@pytest.mark.parametrize(
    ("entity_type", "properties", "embedded"),
    [
        (NodeType.PREFERENCE, {"statement": "prefers dark mode"}, "prefers dark mode"),
        (NodeType.FACT, {"subject": "paul", "object": "Bucharest"}, "Bucharest"),
        (NodeType.PERSON, {"role": "researcher"}, "person: Alice\nrole: researcher"),
    ],
)
async def test_a_new_node_keeps_the_vector_it_was_deduplicated_with(
    mocker: MockerFixture,
    entity_type: NodeType,
    properties: dict[str, Any],
    embedded: str,
) -> None:
    dedupe = _patch_dedupe(mocker)
    model = _RecordingEmbeddingModel()
    user_id = PydanticObjectId()

    node_id, _, _ = await _add(
        user_id,
        entity_type=entity_type,
        properties=properties,
        embedding_model=model,
        resolver=_resolver("canonical alice"),
    )

    assert model.calls == [([embedded], "document")]
    assert dedupe.await_args.kwargs["embedding"] == _VECTOR
    row = (await _rows(user_id))[node_id]
    assert from_stored_vector(row["embedding"]) == pytest.approx(_VECTOR)
    assert row["canonical_name"] == "canonical alice"


async def test_a_precomputed_vector_is_reused_without_a_rate_limit_slot(
    mocker: MockerFixture,
) -> None:
    dedupe = _patch_dedupe(mocker)
    rate_limit = mocker.patch("tree.models.throttle.rate_limit", new=AsyncMock())
    user_id = PydanticObjectId()

    node_id, _, _ = await _add(user_id, embedding_model=_CachedSingleEmbedding(_VECTOR))

    assert dedupe.await_args.kwargs["embedding"] == _VECTOR
    row = (await _rows(user_id))[node_id]
    assert from_stored_vector(row["embedding"]) == pytest.approx(_VECTOR)
    rate_limit.assert_not_awaited()


@pytest.mark.parametrize("skipped", [[[]], []])
async def test_an_unembeddable_entity_is_written_pending_its_embedding(
    mocker: MockerFixture, skipped: list[list[float]]
) -> None:
    dedupe = _patch_dedupe(mocker)
    mocker.patch(
        "tree.memory.graph.add_entity._embed_chunk_resilient",
        new=AsyncMock(return_value=skipped),
    )
    user_id = PydanticObjectId()

    node_id, _, _ = await _add(user_id)

    assert dedupe.await_args.kwargs["embedding"] == []
    assert "embedding" not in (await _rows(user_id))[node_id]


@pytest.mark.parametrize(
    ("strategy", "merged_properties"),
    [
        (MergeStrategy.KEEP_PRIMARY, {"bio": "short", "tags": ["a"], "age": 30}),
        (MergeStrategy.KEEP_ALIASES, {"bio": "short", "tags": ["a"], "age": 30}),
        (
            MergeStrategy.MERGE_PROPERTIES,
            {"bio": "much longer", "tags": ["a", "b"], "age": 30, "city": "Bucharest"},
        ),
    ],
)
async def test_a_duplicate_is_folded_into_its_canonical_once(
    mocker: MockerFixture,
    strategy: MergeStrategy,
    merged_properties: dict[str, Any],
) -> None:
    user_id = PydanticObjectId()
    old_source, new_source = PydanticObjectId(), PydanticObjectId()
    canonical_id = await _insert_canonical(user_id, [old_source])
    _patch_dedupe(mocker, "merged", canonical_id)

    for _ in range(2):
        node_id, _, dedup = await _add(
            user_id,
            "alice corp",
            properties={
                "bio": "much longer",
                "tags": ["b"],
                "age": 99,
                "city": "Bucharest",
            },
            source_id=new_source,
            dedup_config=DeduplicationConfig(merge_strategy=strategy),
        )

    assert (node_id, dedup.applied_strategy) == (canonical_id, strategy)
    rows = await _rows(user_id)
    assert rows.keys() == {canonical_id}
    canonical = rows[canonical_id]
    assert canonical["aliases"] == ["alice corp"]
    assert sorted(canonical["sources"]) == sorted([old_source, new_source])
    assert canonical["properties"] == merged_properties


async def test_a_possible_duplicate_is_written_and_queued_for_review(
    mocker: MockerFixture,
) -> None:
    user_id = PydanticObjectId()
    canonical_id = await _insert_canonical(user_id, [])
    _patch_dedupe(mocker, "flagged", canonical_id)

    node_id, _, dedup = await _add(user_id, "Alyce")

    rows = await _rows(user_id)
    edge = rows.pop(f"{node_id}|same_as|{canonical_id}")
    assert rows.keys() == {canonical_id, node_id}
    assert (edge["source_node_id"], edge["target_node_id"]) == (node_id, canonical_id)
    assert (
        edge["properties"].items()
        >= {"status": "pending", "confidence": 0.9, "match_type": "embedding"}.items()
    )
    assert dedup.applied_strategy is None


async def test_an_entity_is_never_merged_into_itself(mocker: MockerFixture) -> None:
    user_id = PydanticObjectId()
    own_id = f"{user_id}:person:alice"
    _patch_dedupe(mocker, "merged", own_id)

    for _ in range(2):
        node_id, _, dedup = await _add(user_id)

    assert (node_id, dedup.action) == (own_id, "none")
    rows = await _rows(user_id)
    assert rows.keys() == {own_id}
    assert rows[own_id]["aliases"] == []


async def test_two_users_never_share_a_row(mocker: MockerFixture) -> None:
    _patch_dedupe(mocker)
    users = [PydanticObjectId(), PydanticObjectId()]

    for user_id in users:
        await _add(user_id)

    for user_id in users:
        assert (await _rows(user_id)).keys() == {f"{user_id}:person:alice"}


@given(
    entity_type=st.sampled_from([NodeType.PREFERENCE, NodeType.FACT, NodeType.PERSON]),
    text=st.text(st.sampled_from("ab \n\x00\ud800"), max_size=8),
)
def test_the_backfill_embeds_the_same_clean_text_as_the_inline_writer(
    entity_type: NodeType, text: str
) -> None:
    properties = {"statement": text, "object": text}

    inline = prospective_entity_embedding_text(
        entity_type=entity_type,
        name="alice",
        canonical_name="alice",
        properties=properties,
    )

    assert inline == node_embedding_text(
        {
            "type": entity_type.value,
            "name": "alice",
            "canonical_name": "alice",
            "properties": properties,
        }
    )
    assert inline.strip()
    assert strip_invalid_chars(inline) == inline
