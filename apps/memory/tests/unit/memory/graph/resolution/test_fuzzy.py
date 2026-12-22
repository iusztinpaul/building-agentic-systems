import pytest
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tree.entities.memory import NodeType
from tree.memory.graph.resolution import FuzzyMatchResolver

_NAMES = st.text(alphabet="abc ", max_size=8)


@given(
    name=_NAMES,
    candidates=st.lists(_NAMES, max_size=5),
    threshold=st.floats(min_value=0.1, max_value=1.0),
)
def test_a_match_is_a_real_candidate_scored_within_threshold_and_one(
    name: str, candidates: list[str], threshold: float
) -> None:
    result = FuzzyMatchResolver(threshold=threshold).resolve(
        name, NodeType.PERSON, candidate_names=candidates
    )

    if result.match_type == "none":
        assert (result.canonical_name, result.confidence) == (name, 0.0)
    else:
        assert result.canonical_name in candidates
        assert threshold <= result.confidence <= 1.0


@given(name=_NAMES, candidates=st.lists(_NAMES, max_size=5))
def test_no_single_candidate_beats_the_chosen_one(
    name: str, candidates: list[str]
) -> None:
    resolver = FuzzyMatchResolver(threshold=0.5)

    chosen = resolver.resolve(name, NodeType.PERSON, candidate_names=candidates)

    for candidate in candidates:
        alone = resolver.resolve(name, NodeType.PERSON, candidate_names=[candidate])
        assert alone.confidence <= chosen.confidence


def test_best_score_wins_over_the_first_one_above_the_threshold() -> None:
    result = FuzzyMatchResolver(threshold=0.8).resolve(
        "alice smith",
        NodeType.PERSON,
        candidate_names=["Alyce Smyth", "ALICE  Smyth", "Bob"],
    )

    assert result.match_type == "fuzzy"
    assert result.canonical_name == "ALICE  Smyth"


@pytest.mark.parametrize(("threshold", "expected"), [(0.5, "fuzzy"), (0.99, "none")])
def test_threshold_controls_match(threshold: float, expected: str) -> None:
    result = FuzzyMatchResolver(threshold=threshold).resolve(
        "alice", NodeType.PERSON, candidate_names=["alicia"]
    )

    assert result.match_type == expected


def test_word_order_does_not_matter_by_default() -> None:
    result = FuzzyMatchResolver().resolve(
        "smith alice", NodeType.PERSON, candidate_names=["Alice Smith"]
    )

    assert result.canonical_name == "Alice Smith"


def test_missing_rapidfuzz_degrades_to_a_miss(mocker: MockerFixture) -> None:
    mocker.patch.dict("sys.modules", {"rapidfuzz": None})

    result = FuzzyMatchResolver().resolve(
        "alice", NodeType.PERSON, candidate_names=["alice"]
    )

    assert result.match_type == "none"
