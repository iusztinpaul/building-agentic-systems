"""Unit tests for **Parent-document retrieval** (``tree.memory.rag.retrieval``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tests.unit.memory.conftest import FakeMemoryCollection
from tree.entities.memory import MEMORY_COLLECTION
from tree.memory.rag.retrieval import group_children_by_parent, retrieve_parents
from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.types import HybridSearchResult, RetrievalResult, ScoredHit
from tree.models.fake_model import FakeEmbeddingModel

_USER = PydanticObjectId("507f1f77bcf86cd799439011")
_OTHER_USER = PydanticObjectId("507f1f77bcf86cd799439022")

MakeCollection = Callable[..., FakeMemoryCollection]
MakeRow = Callable[..., dict[str, Any]]


async def _retrieve(
    collection: FakeMemoryCollection, *, top_k: int = 10
) -> RetrievalResult:
    return await retrieve_parents(
        {"db": {MEMORY_COLLECTION: collection}},
        "db",
        "alpha",
        FakeEmbeddingModel(dimensions=4),
        _USER,
        top_k=top_k,
    )


@pytest.fixture
def children(make_child_row: MakeRow) -> list[dict[str, Any]]:
    """Matching children, best first: ``c0`` and ``c1`` of p1, ``c2`` of p2."""

    return [
        make_child_row(_USER, "c0", parent_id="p1", content="alpha zero"),
        make_child_row(_USER, "c1", parent_id="p1", content="alpha one"),
        make_child_row(_USER, "c2", parent_id="p2", content="alpha two"),
    ]


class TestGroupChildrenByParent:
    @given(
        hits=st.lists(
            st.tuples(
                st.integers(0, 20), st.integers(0, 3), st.sampled_from([0.1, 0.2, 0.3])
            ),
            unique_by=lambda hit: hit[0],
            max_size=8,
        ).flatmap(lambda hits: st.tuples(st.just(hits), st.permutations(hits)))
    )
    def test_ranking_ignores_the_order_hits_arrive_in(
        self, hits: tuple[list[tuple[int, int, float]], list[tuple[int, int, float]]]
    ) -> None:
        """Tied scores are routine, so ties must not reorder between calls."""

        original, shuffled = (
            [
                ScoredHit(doc={"_id": f"c{c}", "parent_id": f"p{p}"}, score=score)
                for c, p, score in order
            ]
            for order in hits
        )

        grouped = group_children_by_parent(original)

        assert list(grouped.items()) == list(group_children_by_parent(shuffled).items())
        assert sorted(
            child.child_id for group in grouped.values() for child in group
        ) == sorted(hit.doc["_id"] for hit in original)
        for group in grouped.values():
            scores = [child.score for child in group]
            assert scores == sorted(scores, reverse=True)
        best = [group[0].score for group in grouped.values()]
        assert best == sorted(best, reverse=True)

    def test_a_hit_without_a_parent_is_dropped(self) -> None:
        orphan = ScoredHit(doc={"_id": "c9", "parent_id": None}, score=0.5)

        assert group_children_by_parent([orphan]) == {}


class TestRetrieveParents:
    async def test_returns_each_parent_once_with_its_matches_and_document(
        self,
        make_collection: MakeCollection,
        make_parent_row: MakeRow,
        make_document_row: MakeRow,
        children: list[dict[str, Any]],
    ) -> None:
        """The document row wins over the stale copy on the chunk."""

        collection = make_collection(
            [
                make_document_row(_USER, "doc1", title="Current", date="2026-09-05"),
                make_parent_row(_USER, "p1", content="parent one", title="Stale"),
                make_parent_row(_USER, "p2", content="parent two", chunk_index=1),
                *children,
            ]
        )

        result = await _retrieve(collection)

        assert (result.outcome, result.search_mode) == ("found", "hybrid")
        assert [
            (p.parent_id, p.content, [c.child_id for c in p.matched_children])
            for p in result.parents
        ] == [("p1", "parent one", ["c0", "c1"]), ("p2", "parent two", ["c2"])]
        first = result.parents[0]
        assert first.score == first.matched_children[0].score
        assert first.document.model_dump() == {
            "document_id": "doc1",
            "title": "Current",
            "source_type": "file",
            "source_uri": "file://doc1",
            "date": "2026-09-05",
        }

    @pytest.mark.parametrize("foreign", [False, True], ids=["deleted", "other-tenant"])
    async def test_an_unreadable_document_falls_back_to_the_chunk_metadata(
        self,
        make_collection: MakeCollection,
        make_parent_row: MakeRow,
        make_document_row: MakeRow,
        children: list[dict[str, Any]],
        foreign: bool,
    ) -> None:
        rows = [make_parent_row(_USER, "p1", title="Copied title"), *children]
        if foreign:
            rows.append(make_document_row(_OTHER_USER, "doc1", title="Secret"))

        result = await _retrieve(make_collection(rows))

        assert [p.document.title for p in result.parents] == ["Copied title"]

    @pytest.mark.parametrize("foreign", [False, True], ids=["deleted", "other-tenant"])
    async def test_an_unreadable_parent_is_dropped_but_the_search_found_something(
        self,
        make_collection: MakeCollection,
        make_parent_row: MakeRow,
        children: list[dict[str, Any]],
        foreign: bool,
    ) -> None:
        rows = list(children)
        if foreign:
            rows.append(make_parent_row(_OTHER_USER, "p1"))

        result = await _retrieve(make_collection(rows))

        assert (result.outcome, result.parents) == ("found", [])

    async def test_a_parent_with_many_matches_does_not_crowd_out_the_next(
        self,
        make_collection: MakeCollection,
        make_parent_row: MakeRow,
        make_child_row: MakeRow,
    ) -> None:
        owners = ["p0", "p0", "p0", "p1", "p2"]
        collection = make_collection(
            [
                *(make_parent_row(_USER, name) for name in ("p0", "p1", "p2")),
                *(
                    make_child_row(_USER, f"c{i}", parent_id=owner, content="alpha")
                    for i, owner in enumerate(owners)
                ),
            ]
        )

        result = await _retrieve(collection, top_k=2)

        assert [parent.parent_id for parent in result.parents] == ["p0", "p1"]

    @pytest.mark.parametrize("top_k", [0, -1])
    async def test_asking_for_no_parents_runs_no_query(
        self,
        make_collection: MakeCollection,
        children: list[dict[str, Any]],
        top_k: int,
    ) -> None:
        """A zero limit would make both legs raise and read as an outage."""

        collection = make_collection(children)

        result = await _retrieve(collection, top_k=top_k)

        assert result.parents == []
        assert collection.pipelines == []

    @pytest.mark.parametrize("search_mode", ["hybrid", "text_only"])
    @pytest.mark.parametrize("found", [True, False])
    async def test_reports_the_outcome_and_the_search_mode(
        self,
        mocker: MockerFixture,
        make_collection: MakeCollection,
        make_parent_row: MakeRow,
        children: list[dict[str, Any]],
        search_mode: str,
        found: bool,
    ) -> None:
        hits = [ScoredHit(doc=children[0], score=0.9)] if found else []
        mocker.patch(
            "tree.memory.rag.retrieval.hybrid_search",
            return_value=HybridSearchResult(hits=hits, search_mode=search_mode),
        )

        result = await _retrieve(make_collection([make_parent_row(_USER, "p1")]))

        assert result.search_mode == search_mode
        assert result.outcome == ("found" if found else "nothing_found")
        assert len(result.parents) == len(hits)

    async def test_an_unavailable_search_is_not_an_empty_answer(
        self, mocker: MockerFixture, make_collection: MakeCollection
    ) -> None:
        mocker.patch(
            "tree.memory.rag.retrieval.hybrid_search",
            side_effect=SearchUnavailableError("both legs are down"),
        )

        with pytest.raises(SearchUnavailableError):
            await _retrieve(make_collection())
