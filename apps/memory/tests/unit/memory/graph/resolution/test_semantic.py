from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.entities.memory import NodeType
from tree.memory.graph.resolution import SemanticMatchResolver
from tree.models.base import BaseEmbeddingModel, EmbeddingRole

_COORD = st.floats(min_value=-100, max_value=100, allow_subnormal=False)
_VECTOR = st.lists(_COORD, min_size=3, max_size=3)


class _ScriptedEmbeddingModel(BaseEmbeddingModel):
    """Returns the scripted vector of each text, or a constant one."""

    def __init__(self, scripted: dict[str, list[float]] | None = None) -> None:
        self._scripted = scripted or {}
        self.calls: list[list[str]] = []
        self.roles: list[EmbeddingRole | None] = []

    @property
    def dimensions(self) -> int:
        return 2

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        self.calls.append(list(texts))
        self.roles.append(input_type)
        return [self._scripted.get(text, [1.0, 1.0]) for text in texts]


@given(a=_VECTOR, b=_VECTOR)
def test_cosine_is_symmetric_and_within_zero_and_one(
    a: list[float], b: list[float]
) -> None:
    score = SemanticMatchResolver._cosine_similarity(a, b)

    assert 0.0 <= score <= 1.0
    assert score == SemanticMatchResolver._cosine_similarity(b, a)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ([1.0, 0.0], [5.0, 0.0], 1.0),
        ([1.0, 0.0], [1.0, 1.0], math.sqrt(0.5)),
        ([1.0, 0.0], [-1.0, 0.0], 0.0),
        ([0.0, 0.0], [1.0, 0.0], 0.0),
    ],
    ids=["parallel", "45-degrees", "opposite", "zero-norm"],
)
def test_cosine_of_known_angles(
    a: list[float], b: list[float], expected: float
) -> None:
    assert SemanticMatchResolver._cosine_similarity(a, b) == pytest.approx(expected)


async def test_most_similar_candidate_above_the_threshold_wins() -> None:
    model = _ScriptedEmbeddingModel(
        {
            "alice": [1.0, 0.0],
            "Alicia": [0.85, 0.5],
            "Alice Smith": [0.95, 0.05],
            "Bob": [0.0, 1.0],
        }
    )

    result = await SemanticMatchResolver(model, threshold=0.80).resolve(
        "alice", NodeType.PERSON, candidate_names=["Alicia", "Alice Smith", "Bob"]
    )

    assert result.match_type == "semantic"
    assert result.canonical_name == "Alice Smith"
    assert 0.80 <= result.confidence <= 1.0


async def test_no_match_when_all_below_threshold() -> None:
    model = _ScriptedEmbeddingModel({"alice": [1.0, 0.0], "Alicia": [1.0, 1.0]})

    result = await SemanticMatchResolver(model, threshold=0.80).resolve(
        "alice", NodeType.PERSON, candidate_names=["Alicia"]
    )

    assert result.match_type == "none"
    assert result.canonical_name == "alice"
    assert result.confidence == 0.0


async def test_no_candidates_costs_no_embedding_request() -> None:
    model = _ScriptedEmbeddingModel()

    result = await SemanticMatchResolver(model).resolve(
        "alice", NodeType.PERSON, candidate_names=[]
    )

    assert result.match_type == "none"
    assert model.calls == []


async def test_full_cache_evicts_the_least_recently_used_name() -> None:
    model = _ScriptedEmbeddingModel()
    resolver = SemanticMatchResolver(model, cache_max_size=3)

    for candidates in (["b", "c"], ["d"], ["c"], ["b"]):
        await resolver.resolve("a", NodeType.PERSON, candidate_names=candidates)

    assert model.calls == [["a"], ["b"], ["c"], ["d"], ["b"]]


async def test_prewarm_sends_one_request_for_distinct_uncached_names() -> None:
    model = _ScriptedEmbeddingModel()
    resolver = SemanticMatchResolver(model)

    await resolver.prewarm_cache(["Alice", "  alice ", "Bob"])
    await resolver.prewarm_cache(["ALICE", "Carol"])
    await resolver.prewarm_cache(["bob"])
    await resolver.resolve("alice", NodeType.PERSON, candidate_names=["BOB", "carol"])

    assert model.calls == [["Alice", "Bob"], ["Carol"]]


async def test_prewarm_respects_the_cache_bound() -> None:
    model = _ScriptedEmbeddingModel()
    resolver = SemanticMatchResolver(model, cache_max_size=3)

    await resolver.prewarm_cache(["a", "b", "c", "d", "e"])
    await resolver.prewarm_cache(["a", "b", "c", "d", "e"])

    assert model.calls[1] == ["a", "b"]


async def test_names_are_embedded_without_a_role() -> None:
    """Name-to-name comparison is symmetric, so no query or document role is sent."""

    model = _ScriptedEmbeddingModel()
    resolver = SemanticMatchResolver(model)

    await resolver.prewarm_cache(["Ada Lovelace"])
    await resolver.resolve(
        "A. Lovelace", NodeType.PERSON, candidate_names=["Ada Lovelace"]
    )

    assert model.roles == [None, None]
