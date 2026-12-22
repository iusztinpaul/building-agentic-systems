"""Unit tests for the hybrid seed search (``tree.memory.rag.search``)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tests.unit.memory.conftest import FakeMemoryCollection
from tree.memory.rag.indexing import TEXT_SEARCH_INDEX_NAME, VECTOR_INDEX_NAME
from tree.memory.rag.search import (
    SearchUnavailableError,
    _rrf_fuse,
    hybrid_search,
    min_should_match,
    query_terms,
)
from tree.memory.rag.types import HybridSearchResult
from tree.models.base import EmbeddingRole
from tree.models.exceptions import ExtractionError
from tree.models.fake_model import FakeEmbeddingModel

_USER = PydanticObjectId("507f1f77bcf86cd799439011")
_OTHER_USER = PydanticObjectId("507f1f77bcf86cd799439022")
_CHILD_FILTER = {"type": "chunk", "subtype": "child"}
_CONFIG = "tree.memory.rag.search.app_config.query"

_VECTOR_STAGE = "$vectorSearch"
_TEXT_STAGE = "$search"
_READY = {"status": "READY", "queryable": True}
_BUILDING = {"status": "BUILDING", "queryable": False}

_QUESTION = "What is the ReAct agent tool calling loop?"

MakeCollection = Callable[..., FakeMemoryCollection]
MakeRow = Callable[..., dict[str, Any]]


@pytest.fixture(autouse=True)
def _pinned_knobs(mocker: MockerFixture) -> None:
    """A vector hit needs 0.65; one shared term makes a text hit."""

    mocker.patch(f"{_CONFIG}.min_vector_score", 0.65)
    mocker.patch(f"{_CONFIG}.text_min_match_ratio", 0.0)


class _EmbeddingModel(FakeEmbeddingModel):
    """Records the roles it embeds under; can fail or answer too late."""

    def __init__(self, *, down: bool = False, delay_s: float = 0.0) -> None:
        super().__init__(dimensions=4)
        self._down = down
        self._delay_s = delay_s
        self.roles: list[EmbeddingRole | None] = []

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        if self._down:
            raise ExtractionError("embedding failed: HTTP 503")
        await asyncio.sleep(self._delay_s)
        self.roles.append(input_type)
        return await super().embed(texts, input_type)


async def _search(
    collection: FakeMemoryCollection,
    query: str,
    *,
    model: _EmbeddingModel | None = None,
    limit: int = 10,
    node_filter: dict[str, Any] | None = None,
) -> HybridSearchResult:
    return await hybrid_search(
        collection,
        query,
        model or _EmbeddingModel(),
        _USER,
        limit=limit,
        node_filter=node_filter or {},
    )


def _ids(result: HybridSearchResult) -> list[str]:
    return [hit.doc["_id"] for hit in result.hits]


def _break_leg(collection: FakeMemoryCollection, *stages: str) -> None:
    working_aggregate = collection.aggregate

    async def aggregate(pipeline: list[dict[str, Any]]) -> Any:
        if pipeline[0].keys() & set(stages):
            raise RuntimeError("mongot is unreachable")
        return await working_aggregate(pipeline)

    collection.aggregate = aggregate


def _text_only(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "embedding"}


def _should_clauses(collection: FakeMemoryCollection) -> list[dict[str, Any]]:
    return collection.text_pipeline[0][_TEXT_STAGE]["compound"]["should"]


class TestSeedRows:
    @pytest.mark.parametrize("other_leg", [_TEXT_STAGE, _VECTOR_STAGE])
    @pytest.mark.parametrize(
        ("node_filter", "expected"),
        [(_CHILD_FILTER, {"child"}), ({}, {"child", "entity"})],
        ids=["rag", "graphrag"],
    )
    async def test_each_leg_returns_only_this_tenants_seedable_rows(
        self,
        make_collection: MakeCollection,
        make_child_row: MakeRow,
        make_parent_row: MakeRow,
        make_entity_row: MakeRow,
        node_filter: dict[str, Any],
        expected: set[str],
        other_leg: str,
    ) -> None:
        """Fusion would bring back any row that only one leg excluded."""

        collection = make_collection(
            [
                make_child_row(_USER, "child", content="alpha"),
                make_entity_row(_USER, "entity", name="alpha"),
                make_parent_row(_USER, "parent", content="alpha"),
                make_child_row(_OTHER_USER, "foreign", content="alpha"),
                {**make_child_row(_USER, "edge", content="alpha"), "kind": "edge"},
            ]
        )
        _break_leg(collection, other_leg)

        result = await _search(collection, "alpha", node_filter=node_filter)

        assert set(_ids(result)) == expected

    @pytest.mark.parametrize(
        ("node_filter", "row_user", "row_kind"),
        [
            ({"user_id": _OTHER_USER}, _OTHER_USER, "node"),
            ({"kind": "edge"}, _USER, "edge"),
        ],
        ids=["user-id", "kind"],
    )
    @pytest.mark.parametrize("other_leg", [_TEXT_STAGE, _VECTOR_STAGE])
    async def test_a_colliding_filter_cannot_widen_either_leg(
        self,
        make_collection: MakeCollection,
        make_child_row: MakeRow,
        node_filter: dict[str, Any],
        row_user: PydanticObjectId,
        row_kind: str,
        other_leg: str,
    ) -> None:
        row = {**make_child_row(row_user, content="alpha"), "kind": row_kind}
        collection = make_collection([row])
        _break_leg(collection, other_leg)

        result = await _search(collection, "alpha", node_filter=node_filter)

        assert result.hits == []

    @pytest.mark.parametrize(
        "node_filter",
        [{"merged_into": "x"}, {"type": {"$in": ["chunk", "person"]}}],
        ids=["path-not-in-the-index", "non-scalar-value"],
    )
    async def test_a_filter_the_text_index_cannot_apply_raises(
        self, make_collection: MakeCollection, node_filter: dict[str, Any]
    ) -> None:
        """A caller's mistake must not read as a dead text leg."""

        with pytest.raises(ValueError, match="node_filter"):
            await _search(make_collection(), "alpha", node_filter=node_filter)

    async def test_a_row_found_by_both_legs_ranks_first_within_the_limit(
        self, make_collection: MakeCollection, make_child_row: MakeRow
    ) -> None:
        collection = make_collection(
            [
                make_child_row(_USER, "vector-only", content="beta"),
                make_child_row(_USER, "both", content="alpha"),
                _text_only(make_child_row(_USER, "text-only", content="alpha")),
            ]
        )

        result = await _search(collection, "alpha", limit=2)

        assert _ids(result) == ["both", "vector-only"]
        assert result.hits[0].score > result.hits[1].score

    async def test_queries_the_declared_indexes_under_the_query_role(
        self, make_collection: MakeCollection
    ) -> None:
        collection, model = make_collection(), _EmbeddingModel()

        await _search(collection, "alpha", model=model)

        assert (
            collection.vector_pipeline[0][_VECTOR_STAGE]["index"] == VECTOR_INDEX_NAME
        )
        assert collection.text_pipeline[0][_TEXT_STAGE]["index"] == (
            TEXT_SEARCH_INDEX_NAME
        )
        assert model.roles == ["query"]


class TestSearchMode:
    """An unavailable leg is reported; an empty one is a result."""

    @pytest.mark.parametrize(
        ("broken", "mode"),
        [(_VECTOR_STAGE, "text_only"), (_TEXT_STAGE, "vector_only")],
    )
    async def test_one_failing_leg_leaves_the_other_ones_hits(
        self,
        make_collection: MakeCollection,
        make_child_row: MakeRow,
        broken: str,
        mode: str,
    ) -> None:
        collection = make_collection([make_child_row(_USER, "c0", content="alpha")])
        _break_leg(collection, broken)

        result = await _search(collection, "alpha")

        assert (result.search_mode, _ids(result)) == (mode, ["c0"])

    @pytest.mark.parametrize("failure", [{"down": True}, {"delay_s": 5.0}])
    async def test_an_unembeddable_query_runs_text_only(
        self,
        make_collection: MakeCollection,
        make_child_row: MakeRow,
        mocker: MockerFixture,
        failure: dict[str, Any],
    ) -> None:
        mocker.patch(f"{_CONFIG}.embedding_timeout_seconds", 0.01)
        collection = make_collection([make_child_row(_USER, "c0", content="alpha")])

        result = await _search(collection, "alpha", model=_EmbeddingModel(**failure))

        assert (result.search_mode, _ids(result)) == ("text_only", ["c0"])

    @pytest.mark.parametrize(
        ("broken", "embedding_down"),
        [((_VECTOR_STAGE, _TEXT_STAGE), False), ((_TEXT_STAGE,), True)],
        ids=["mongot-down", "embedding-and-text-down"],
    )
    async def test_no_available_leg_raises(
        self,
        make_collection: MakeCollection,
        broken: tuple[str, ...],
        embedding_down: bool,
    ) -> None:
        collection = make_collection()
        _break_leg(collection, *broken)

        with pytest.raises(SearchUnavailableError):
            await _search(
                collection, "alpha", model=_EmbeddingModel(down=embedding_down)
            )

    @pytest.mark.parametrize(
        ("index", "available"),
        [(None, False), (_BUILDING, False), (_READY, True), ({}, True)],
        ids=["absent", "building", "ready", "deployment-without-readiness-fields"],
    )
    @pytest.mark.parametrize(
        ("empty_leg", "other_leg", "degraded_mode"),
        [
            (VECTOR_INDEX_NAME, TEXT_SEARCH_INDEX_NAME, "text_only"),
            (TEXT_SEARCH_INDEX_NAME, VECTOR_INDEX_NAME, "vector_only"),
        ],
    )
    async def test_an_empty_leg_counts_only_if_its_index_can_answer(
        self,
        make_collection: MakeCollection,
        make_child_row: MakeRow,
        index: dict[str, Any] | None,
        available: bool,
        empty_leg: str,
        other_leg: str,
        degraded_mode: str,
    ) -> None:
        """mongot answers a missing index with zero rows, not an error."""

        row = make_child_row(_USER, "c0", content="alpha")
        query = "unrelated"
        if empty_leg == VECTOR_INDEX_NAME:
            row, query = _text_only(row), "alpha"
        catalogue = [{"name": other_leg, **_READY}]
        if index is not None:
            catalogue.append({"name": empty_leg, **index})
        collection = make_collection([row], search_indexes=catalogue)

        result = await _search(collection, query)

        assert result.search_mode == ("hybrid" if available else degraded_mode)
        assert _ids(result) == ["c0"]

    async def test_a_failing_index_probe_keeps_the_empty_result(
        self, make_collection: MakeCollection
    ) -> None:
        collection = make_collection()
        collection.list_search_indexes = AsyncMock(side_effect=RuntimeError("down"))

        result = await _search(collection, "alpha")

        assert (result.search_mode, result.hits) == ("hybrid", [])


class TestMinVectorScore:
    async def test_drops_weak_vector_hits(
        self, make_collection: MakeCollection, make_child_row: MakeRow
    ) -> None:
        collection = make_collection(
            [
                {**make_child_row(_USER, name), "_search_score": score}
                for name, score in [("strong", 0.9), ("at-bar", 0.65), ("weak", 0.64)]
            ]
        )

        assert _ids(await _search(collection, "unrelated")) == ["strong", "at-bar"]

    async def test_a_weak_vector_hit_survives_through_an_exact_text_match(
        self, make_collection: MakeCollection, make_child_row: MakeRow
    ) -> None:
        """All candidates gated away is a result, so no index is probed."""

        row = make_child_row(_USER, "c0", content="memory-extract-etl-worker")
        collection = make_collection([{**row, "_search_score": 0.1}], search_indexes=[])

        result = await _search(collection, "memory-extract-etl-worker")

        assert (result.search_mode, _ids(result)) == ("hybrid", ["c0"])


class TestTextMatching:
    @pytest.mark.parametrize(
        ("ratio", "expected"),
        [
            (0.0, {"one", "two", "three", "five"}),
            (0.5, {"three", "five"}),
            (1.0, {"five"}),
        ],
    )
    async def test_a_row_must_share_the_configured_part_of_the_question(
        self,
        make_collection: MakeCollection,
        make_child_row: MakeRow,
        mocker: MockerFixture,
        ratio: float,
        expected: set[str],
    ) -> None:
        mocker.patch(f"{_CONFIG}.text_min_match_ratio", ratio)
        contents = {
            "none": "what is the",
            "one": "the tool registry",
            "two": "the tool calling contract",
            "three": "the agent tool calling contract",
            "five": "a react agent calling a tool in a loop",
        }
        collection = make_collection(
            [
                _text_only(make_child_row(_USER, name, content=content))
                for name, content in contents.items()
            ]
        )

        assert set(_ids(await _search(collection, _QUESTION))) == expected

    async def test_an_alias_matches(
        self, make_collection: MakeCollection, make_entity_row: MakeRow
    ) -> None:
        entity = _text_only(make_entity_row(_USER, "e1", name="Paul"))
        collection = make_collection([{**entity, "aliases": ["pauliusz"]}])

        assert _ids(await _search(collection, "pauliusz")) == ["e1"]

    async def test_a_version_number_does_not_match_its_digits(
        self, make_collection: MakeCollection, make_child_row: MakeRow
    ) -> None:
        collection = make_collection(
            [
                _text_only(make_child_row(_USER, "digits", content="page 4 of 1")),
                _text_only(make_child_row(_USER, "version", content="gpt 4.1 costs")),
            ]
        )

        assert _ids(await _search(collection, "4.1")) == ["version"]

    async def test_a_pasted_page_stays_under_the_clause_limit(
        self, make_collection: MakeCollection
    ) -> None:
        """mongot rejects more than 1024 clauses, one per term and path."""

        collection = make_collection()

        await _search(collection, " ".join(f"term{i}" for i in range(2000)))

        clauses = _should_clauses(collection)
        assert clauses[0]["text"]["query"] == "term0"
        assert sum(len(clause["text"]["path"]) for clause in clauses) < 1024

    async def test_a_question_without_content_words_sends_no_text_query(
        self, make_collection: MakeCollection, make_child_row: MakeRow
    ) -> None:
        """Atlas rejects an empty clause list."""

        collection = make_collection(
            [make_child_row(_USER, "c0")],
            search_indexes=[{"name": VECTOR_INDEX_NAME, **_READY}],
        )

        result = await _search(collection, "what is it")

        assert not any(_TEXT_STAGE in pipeline[0] for pipeline in collection.pipelines)
        assert (result.search_mode, _ids(result)) == ("hybrid", ["c0"])


class TestQueryTerms:
    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            (_QUESTION, ["react", "agent", "tool", "calling", "loop"]),
            ("Pydantic pydantic outputs", ["pydantic", "outputs"]),
            ("vector-like bread.", ["vector", "like", "bread"]),
            ("gpt-4.1 e.g. 0.70", ["gpt", "4.1", "e.g", "0.70"]),
        ],
        ids=["question-words", "repeats", "punctuation", "dotted"],
    )
    def test_keeps_distinct_content_words(
        self, query: str, expected: list[str]
    ) -> None:
        assert query_terms(query) == expected

    @given(
        words=st.lists(
            st.one_of(
                st.sampled_from(
                    ["What", "is", "THE", "Agent", "agent", "4.1", "don't"]
                ),
                st.text(max_size=8),
            ),
            max_size=100,
        )
    )
    def test_terms_are_distinct_and_stable(self, words: list[str]) -> None:
        terms = query_terms(" ".join(words))

        assert len(set(terms)) == len(terms)
        assert query_terms(" ".join(terms)) == terms

    def test_words_the_index_drops_never_count(self) -> None:
        """Lucene's English stop words are not indexed, so they cannot match."""

        lucene_stop_words = (
            "a an and are as at be but by for if in into is it no not of on or such "
            "that the their then there these they this to was will with"
        )

        assert query_terms(lucene_stop_words) == []


class TestMinShouldMatch:
    @given(term_count=st.integers(1, 64), percent=st.integers(0, 100))
    def test_is_the_smallest_count_that_reaches_the_ratio(
        self, term_count: int, percent: int
    ) -> None:
        k = min_should_match(term_count, percent / 100)

        assert 1 <= k <= term_count
        assert 100 * k >= percent * term_count
        assert k == 1 or 100 * (k - 1) < percent * term_count

    def test_no_terms_need_no_match(self) -> None:
        assert min_should_match(0, 0.5) == 0


_rankings = st.lists(st.integers(0, 15), unique=True, max_size=10).map(
    lambda ids: [{"_id": row_id} for row_id in ids]
)


class TestReciprocalRankFusion:
    @given(vector=_rankings, text=_rankings, k=st.integers(1, 100))
    def test_each_list_adds_a_share_that_shrinks_with_rank(
        self, vector: list[dict[str, Any]], text: list[dict[str, Any]], k: int
    ) -> None:
        fused = _rrf_fuse(vector, text, k=k)
        alone = [_rrf_fuse(vector, [], k=k), _rrf_fuse([], text, k=k)]

        assert fused.keys() == {row["_id"] for row in vector + text}
        for row_id, item in fused.items():
            shares = [leg[row_id]["score"] for leg in alone if row_id in leg]
            assert item["score"] == pytest.approx(sum(shares))
        for ranking, leg in zip([vector, text], alone, strict=True):
            scores = [leg[row["_id"]]["score"] for row in ranking]
            assert all(score > 0 for score in scores)
            assert scores == sorted(set(scores), reverse=True)

    def test_a_top_hit_scores_one_over_k_plus_one(self) -> None:
        assert _rrf_fuse([{"_id": "x"}], [], k=10)["x"]["score"] == pytest.approx(
            1 / 11
        )
