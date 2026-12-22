"""``MemoryEntry``: ids, indexes, registry-backed validators and stored vectors."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest
from beanie import PydanticObjectId
from bson.binary import Binary, BinaryVectorDtype
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tree.entities.memory import (
    RAG_NODE_TYPES,
    ChunkViz,
    MemoryEntry,
    NodeType,
    build_edge_id,
    build_node_id,
    build_rag_row_id,
    from_stored_vector,
    memory_indexes,
    to_stored_vector,
)
from tree.entities.ontology import EDGE_REGISTRY, NODE_REGISTRY, RELATION_SEMANTICS

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_USER_A = PydanticObjectId("507f1f77bcf86cd799439011")
_USER_B = PydanticObjectId("507f1f77bcf86cd799439012")

_CHUNK_KEYS = st.tuples(
    st.sampled_from([_USER_A, _USER_B]),
    st.text(alphabet=":pc01/-", max_size=6),
    st.integers(0, 12),
    st.none() | st.integers(0, 12),
)


def _node(**overrides: Any) -> MemoryEntry:
    fields = {
        "id": "row",
        "user_id": _USER_A,
        "kind": "node",
        "type": "person",
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    return MemoryEntry(**{**fields, **overrides})


def _edge(edge_type: str, source: str, target: str, **overrides: Any) -> MemoryEntry:
    return _node(
        kind="edge",
        type=edge_type,
        source_node_id="source",
        source_type=source,
        target_node_id="target",
        target_type=target,
        **overrides,
    )


class TestIds:
    def test_a_node_id_starts_with_its_tenant(self) -> None:
        assert build_node_id(_USER_A, "person", "alice") == f"{_USER_A}:person:alice"
        assert build_node_id(_USER_A, NodeType.PERSON, "alice") == build_node_id(
            _USER_A, "person", "alice"
        )

    @pytest.mark.parametrize(
        ("position", "suffix"), [((), ""), ((2,), ":p2"), ((2, 5), ":p2:c5")]
    )
    def test_a_rag_row_id_is_the_tenant_the_uri_and_the_position(
        self, position: tuple[int, ...], suffix: str
    ) -> None:
        row_id = build_rag_row_id(_USER_A, "chunk", "https://x.com/a", *position)

        assert row_id == f"{_USER_A}:chunk:https://x.com/a{suffix}"

    @given(_CHUNK_KEYS, _CHUNK_KEYS)
    def test_two_chunks_never_share_an_id(
        self, one: tuple[Any, ...], other: tuple[Any, ...]
    ) -> None:
        def _row_id(key: tuple[Any, ...]) -> str:
            user_id, uri, parent, child = key
            return build_rag_row_id(user_id, "chunk", uri, parent, child)

        assert (_row_id(one) == _row_id(other)) is (one == other)

    def test_a_child_position_needs_its_parent(self) -> None:
        with pytest.raises(ValueError, match="child_index requires parent_index"):
            build_rag_row_id(_USER_A, "chunk", "https://x.com/a", child_index=0)

    def test_an_edge_id_joins_both_endpoints_and_the_type(self) -> None:
        assert build_edge_id("u:person:a", "has", "u:object:b") == (
            "u:person:a|has|u:object:b"
        )


@pytest.mark.parametrize("mode", ["rag", "graphrag"])
def test_every_unfiltered_index_leads_with_the_tenant_and_skips_the_vector(
    mode: Any,
) -> None:
    for index in memory_indexes(mode):
        keys = list(index.document["key"])
        assert "embedding" not in keys
        assert keys[0] == "user_id" or "partialFilterExpression" in index.document


class TestRegistryValidation:
    @pytest.mark.parametrize("kind", ["node", "edge"])
    async def test_an_unregistered_type_is_rejected(self, kind: str) -> None:
        with pytest.raises(ValidationError, match=f"not a registered {kind} type"):
            _node(kind=kind, type="dragon")

    @pytest.mark.parametrize(
        ("node_type", "subtype"),
        [
            ("person", "individual"),
            ("person", None),
            ("object", "task"),
            ("chunk", "child"),
            ("document", "anything"),
        ],
        ids=["closed", "left-out", "tree-extension", "child-chunk", "freeform"],
    )
    async def test_an_allowed_subtype_is_accepted(
        self, node_type: str, subtype: str | None
    ) -> None:
        assert _node(type=node_type, subtype=subtype).subtype == subtype

    @pytest.mark.parametrize(
        ("node_type", "subtype"), [("person", "dragon"), ("chunk", "section")]
    )
    async def test_a_subtype_outside_the_closed_set_is_rejected(
        self, node_type: str, subtype: str
    ) -> None:
        with pytest.raises(ValidationError, match="not in allowed set"):
            _node(type=node_type, subtype=subtype)

    @pytest.mark.parametrize("edge_type", sorted(set(EDGE_REGISTRY) - {"related_to"}))
    async def test_an_edge_accepts_exactly_its_registered_pairs(
        self, edge_type: str
    ) -> None:
        allowed = set(EDGE_REGISTRY[edge_type].allowed_pairs)

        assert _accepted_pairs(edge_type) == allowed

    @pytest.mark.parametrize("semantic_type", sorted(RELATION_SEMANTICS))
    async def test_a_relation_accepts_exactly_the_pairs_of_its_semantic(
        self, semantic_type: str
    ) -> None:
        allowed = set(RELATION_SEMANTICS[semantic_type].allowed_pairs)

        accepted = _accepted_pairs("related_to", semantic_type=semantic_type)

        assert accepted == allowed

    async def test_a_relation_has_a_direction(self) -> None:
        _edge("related_to", "person", "organization", semantic_type="employed_by")

        with pytest.raises(ValidationError, match="does not allow pair"):
            _edge("related_to", "organization", "person", semantic_type="employed_by")

    @pytest.mark.parametrize(
        ("edge_type", "semantic_type", "message"),
        [
            ("related_to", None, "requires a non-None 'semantic_type'"),
            ("related_to", "befriends", "not a registered relation semantic"),
            ("has", "has_task", "reserved for type='related_to'"),
        ],
    )
    async def test_a_semantic_belongs_to_related_to_and_only_there(
        self, edge_type: str, semantic_type: str | None, message: str
    ) -> None:
        with pytest.raises(ValidationError, match=message):
            _edge(edge_type, "person", "object", semantic_type=semantic_type)

    @pytest.mark.parametrize("node_type", sorted(RAG_NODE_TYPES))
    def test_the_llm_never_extracts_a_rag_row(self, node_type: str) -> None:
        assert NODE_REGISTRY[node_type].llm_extractable is False


def _accepted_pairs(edge_type: str, **overrides: Any) -> set[tuple[str, str]]:
    accepted = set()
    for source in NODE_REGISTRY:
        for target in NODE_REGISTRY:
            try:
                _edge(edge_type, source, target, **overrides)
            except ValidationError:
                continue
            accepted.add((source, target))
    return accepted


@pytest.mark.parametrize(
    "field", ["valid_from", "valid_until", "created_at", "updated_at", "merged_at"]
)
async def test_a_naive_date_is_rejected(field: str) -> None:
    with pytest.raises(ValidationError, match="timezone"):
        _node(**{field: datetime(2026, 1, 1)})


class TestClusterFields:
    _VIZ = ChunkViz(x=1.0, y=2.0, run_id="run-1")

    @pytest.mark.parametrize("cluster_id", [-1, 0])
    async def test_a_child_chunk_carries_them_noise_included(
        self, cluster_id: int
    ) -> None:
        row = _node(type="chunk", subtype="child", cluster_id=cluster_id, viz=self._VIZ)

        assert (row.cluster_id, row.viz) == (cluster_id, self._VIZ)

    @pytest.mark.parametrize("field", ["cluster_id", "viz"])
    @pytest.mark.parametrize(
        ("node_type", "subtype"),
        [("chunk", "parent"), ("document", None), ("person", None)],
    )
    async def test_no_other_row_may_carry_either(
        self, node_type: str, subtype: str | None, field: str
    ) -> None:
        value = {"cluster_id": 0, "viz": self._VIZ}[field]

        with pytest.raises(ValidationError, match=f"{field} may only be set on"):
            _node(type=node_type, subtype=subtype, **{field: value})


class TestStoredVector:
    @given(
        st.lists(
            st.floats(width=32, allow_nan=False, allow_infinity=False),
            min_size=1,
            max_size=16,
        )
    )
    def test_a_float32_vector_round_trips_at_four_bytes_per_dimension(
        self, vector: list[float]
    ) -> None:
        stored = to_stored_vector(vector)

        assert isinstance(stored, Binary)
        assert len(stored) == 2 + 4 * len(vector)
        assert from_stored_vector(stored) == vector

    def test_a_numpy_vector_is_stored_like_a_list(self) -> None:
        vector = np.array([0.5, -1.0], dtype=np.float32)

        assert from_stored_vector(to_stored_vector(vector)) == [0.5, -1.0]

    @pytest.mark.parametrize("empty", [[], np.array([])], ids=["list", "numpy"])
    def test_an_empty_vector_is_never_stored(self, empty: Any) -> None:
        with pytest.raises(ValueError, match="empty embedding"):
            to_stored_vector(empty)

    @pytest.mark.parametrize(
        ("value", "vector"), [(None, []), ([], []), ([0.1, 2], [0.1, 2.0])]
    )
    def test_an_absent_or_decoded_vector_reads_as_a_list(
        self, value: list[float] | None, vector: list[float]
    ) -> None:
        assert from_stored_vector(value) == vector

    @pytest.mark.parametrize(
        "value",
        [
            b"\x01\x02",
            bytearray(b"\x01\x02"),
            memoryview(b"\x01\x02"),
            Binary(b"\x01\x02", subtype=5),
            Binary.from_vector([1, 2], BinaryVectorDtype.INT8),
        ],
        ids=["bytes", "bytearray", "memoryview", "other-subtype", "int8"],
    )
    async def test_binary_that_is_not_a_float32_vector_is_never_decoded(
        self, value: Any
    ) -> None:
        with pytest.raises(ValueError, match="expected"):
            from_stored_vector(value)
        with pytest.raises(ValidationError, match="expected"):
            _node(embedding=value)

    async def test_a_stored_row_reads_with_or_without_its_vector(self) -> None:
        row = {
            "_id": "row",
            "user_id": _USER_A,
            "kind": "node",
            "type": "chunk",
            "created_at": _NOW,
            "updated_at": _NOW,
        }
        embedded = {**row, "embedding": to_stored_vector([0.5, -1.0])}

        assert MemoryEntry.model_validate(embedded).embedding == [0.5, -1.0]
        assert MemoryEntry.model_validate(row).embedding is None
