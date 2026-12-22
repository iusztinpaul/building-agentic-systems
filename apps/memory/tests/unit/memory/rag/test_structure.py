"""Unit tests for the rag **Memory structure** reader (``tree.memory.rag.structure``)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tests.unit.memory.conftest import FakeMemoryCollection
from tree.config.app_config import app_config
from tree.entities.memory import MEMORY_COLLECTION
from tree.memory.rag.structure import (
    as_utc,
    fetch_rag_structure,
    fetch_retrieval_structure,
    rank_recent_documents,
    synthesize_part_of_edges,
)
from tree.memory.rag.types import (
    DocumentMeta,
    MatchedChild,
    MemoryStructure,
    RetrievalResult,
    RetrievedParent,
)

_USER = PydanticObjectId("507f1f77bcf86cd799439011")
_OTHER_USER = PydanticObjectId("507f1f77bcf86cd799439022")

MakeCollection = Callable[..., FakeMemoryCollection]
MakeRow = Callable[..., dict[str, Any]]


def _client(collection: FakeMemoryCollection) -> dict[str, dict[str, Any]]:
    return {"db": {MEMORY_COLLECTION: collection}}


def _ranks(result: MemoryStructure) -> dict[str, int]:
    return {row["_id"]: row["doc_rank"] for row in result.nodes}


@pytest.fixture
def tree_rows(
    make_document_row: MakeRow, make_parent_row: MakeRow, make_child_row: MakeRow
) -> Callable[..., list[dict[str, Any]]]:
    """Factory: a document's rows, given ``{parent id: [child ids]}``."""

    def _make(
        doc_id: str,
        spec: dict[str, list[str]],
        user_id: PydanticObjectId = _USER,
        **document: Any,
    ) -> list[dict[str, Any]]:
        doc = make_document_row(user_id, doc_id, **document)
        chunks = []
        for parent_id, child_ids in spec.items():
            chunks.append(make_parent_row(user_id, parent_id, document_id=doc_id))
            chunks += [
                make_child_row(user_id, child_id, parent_id=parent_id)
                for child_id in child_ids
            ]
        return [doc, *({**row, "sources": doc["sources"]} for row in chunks)]

    return _make


def test_part_of_edges_link_loaded_rows_under_the_stored_edge_id() -> None:
    """A row whose parent is not drawn gets no edge to an unknown node."""

    source = PydanticObjectId()
    rows = [
        {"_id": "d", "doc_rank": 2},
        {"_id": "p", "parent_id": "d", "doc_rank": 2, "sources": [source]},
        {"_id": "stray", "parent_id": "not-loaded"},
    ]

    assert synthesize_part_of_edges(rows, _USER) == [
        {
            "_id": "p|part_of|d",
            "kind": "edge",
            "type": "part_of",
            "source_node_id": "p",
            "target_node_id": "d",
            "user_id": _USER,
            "sources": [source],
            "doc_rank": 2,
        }
    ]


class TestRankRecentDocuments:
    def test_published_date_then_creation_date_then_undated(
        self, make_document_row: MakeRow
    ) -> None:
        rows = [
            make_document_row(_USER, "undated", date=None),
            make_document_row(
                _USER,
                "published-2020",
                date="2020-01-01",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            make_document_row(
                _USER,
                "created-2024",
                date="not a date",
                created_at=datetime(2024, 1, 1, tzinfo=UTC),
            ),
            make_document_row(_USER, "published-2025", date="2025-01-01"),
        ]

        assert [row["_id"] for row in rank_recent_documents(rows, 10)] == [
            "published-2025",
            "created-2024",
            "published-2020",
            "undated",
        ]

    @given(
        orders=st.lists(
            st.tuples(st.integers(0, 20), st.integers(1, 3)),
            unique_by=lambda row: row[0],
            max_size=8,
        ).flatmap(lambda rows: st.tuples(st.just(rows), st.permutations(rows))),
        max_docs=st.integers(0, 10),
    )
    def test_the_cut_does_not_depend_on_read_order(
        self,
        orders: tuple[list[tuple[int, int]], list[tuple[int, int]]],
        max_docs: int,
    ) -> None:
        rows, shuffled = (
            [
                {"_id": f"d{i}", "properties": {"date": f"2026-01-0{day}"}}
                for i, day in order
            ]
            for order in orders
        )

        kept = rank_recent_documents(rows, max_docs)

        assert kept == rank_recent_documents(shuffled, max_docs)
        assert len(kept) == min(max_docs, len(rows))
        dropped = [row for row in rows if row not in kept]
        assert all(
            row["properties"]["date"] <= newest["properties"]["date"]
            for row in dropped
            for newest in kept
        )

    @pytest.mark.parametrize(
        "value",
        ["2026-07-01T00:00:00", datetime(2026, 7, 1), "2026-07-01T02:00:00+02:00"],
    )
    def test_a_naive_date_is_read_as_utc(self, value: Any) -> None:
        assert as_utc(value) == datetime(2026, 7, 1, tzinfo=UTC)


class TestFetchRagStructure:
    async def test_returns_every_tree_ranked_newest_document_first(
        self, make_collection: MakeCollection, tree_rows: Callable[..., Any]
    ) -> None:
        new = tree_rows("new", {"p-new": ["c3"]}, date="2026-01-01")
        collection = make_collection(
            [
                *tree_rows("old", {"p-old": ["c1", "c2"]}, date="2025-01-01"),
                *new,
                *tree_rows("foreign", {"p-foreign": ["c4"]}, user_id=_OTHER_USER),
                {**new[1], "_id": "foreign-same-source", "user_id": _OTHER_USER},
            ]
        )

        result = await fetch_rag_structure(_client(collection), "db", _USER)

        assert _ranks(result) == {
            "new": 1,
            "p-new": 1,
            "c3": 1,
            "old": 2,
            "p-old": 2,
            "c1": 2,
            "c2": 2,
        }
        assert {(e["source_node_id"], e["target_node_id"]) for e in result.edges} == {
            ("p-new", "new"),
            ("c3", "p-new"),
            ("p-old", "old"),
            ("c1", "p-old"),
            ("c2", "p-old"),
        }
        assert not any("embedding" in row for row in result.nodes)

    @pytest.mark.parametrize("explicit", [True, False], ids=["argument", "config"])
    async def test_the_cap_keeps_the_newest_documents_whole(
        self,
        mocker: MockerFixture,
        make_collection: MakeCollection,
        tree_rows: Callable[..., Any],
        explicit: bool,
    ) -> None:
        mocker.patch.object(
            app_config.query, "full_graph_max_docs", 100 if explicit else 1
        )
        rows = tree_rows("old", {"p-old": ["c-old"]}, date="2025-01-01")
        rows += tree_rows("new", {"p-new": ["c-new"]}, date="2026-01-01")

        result = await fetch_rag_structure(
            _client(make_collection(rows)),
            "db",
            _USER,
            max_docs=1 if explicit else None,
        )

        assert _ranks(result).keys() == {"new", "p-new", "c-new"}

    async def test_an_empty_memory_is_an_empty_structure(
        self, make_collection: MakeCollection
    ) -> None:
        result = await fetch_rag_structure(_client(make_collection()), "db", _USER)

        assert result == MemoryStructure()


def _retrieved(parent_id: str, document_id: str, *matched: str) -> RetrievedParent:
    return RetrievedParent(
        parent_id=parent_id,
        content="parent",
        score=0.03,
        document=DocumentMeta(document_id=document_id),
        matched_children=[
            MatchedChild(child_id=child_id, content="x", score=0.03)
            for child_id in matched
        ],
    )


class TestFetchRetrievalStructure:
    async def test_ranks_documents_by_their_best_parent(
        self, make_collection: MakeCollection, tree_rows: Callable[..., Any]
    ) -> None:
        rows = tree_rows("doc1", {"p1": ["c1"]}, date="2026-01-01")
        rows += tree_rows("doc2", {"p2": ["c2"], "p3": ["c3"]}, date="2025-01-01")
        retrieval = RetrievalResult(
            parents=[
                _retrieved("p2", "doc2", "c2"),
                _retrieved("p1", "doc1", "c1"),
                _retrieved("p3", "doc2", "c3"),
            ]
        )

        result = await fetch_retrieval_structure(
            _client(make_collection(rows)), "db", _USER, retrieval
        )

        assert _ranks(result) == {
            "doc2": 1,
            "doc1": 2,
            "p2": 1,
            "p1": 2,
            "p3": 1,
            "c1": 2,
            "c2": 1,
            "c3": 1,
        }
        assert not any("embedding" in row for row in result.nodes)

    async def test_draws_only_matched_children_of_retrieved_parents(
        self, make_collection: MakeCollection, tree_rows: Callable[..., Any]
    ) -> None:
        rows = tree_rows("doc1", {"p1": ["c1", "c2"], "p2": ["c4"]})
        retrieval = RetrievalResult(parents=[_retrieved("p1", "doc1", "c2", "c4")])

        result = await fetch_retrieval_structure(
            _client(make_collection(rows)), "db", _USER, retrieval
        )

        assert _ranks(result).keys() == {"doc1", "p1", "c2"}
        assert len(result.edges) == 2

    async def test_another_tenants_rows_are_not_drawn(
        self, make_collection: MakeCollection, tree_rows: Callable[..., Any]
    ) -> None:
        rows = tree_rows("doc1", {"p1": ["c1"]}, user_id=_OTHER_USER)
        retrieval = RetrievalResult(parents=[_retrieved("p1", "doc1", "c1")])

        result = await fetch_retrieval_structure(
            _client(make_collection(rows)), "db", _USER, retrieval
        )

        assert result == MemoryStructure()

    async def test_nothing_retrieved_is_an_empty_structure(
        self, make_collection: MakeCollection, tree_rows: Callable[..., Any]
    ) -> None:
        collection = make_collection(tree_rows("doc1", {"p1": ["c1"]}))

        result = await fetch_retrieval_structure(
            _client(collection), "db", _USER, RetrievalResult()
        )

        assert result == MemoryStructure()
