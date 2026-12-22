import pytest

from tree.entities.memory import NodeType
from tree.memory.graph.resolution import ExactMatchResolver


@pytest.mark.parametrize(
    ("name", "candidates"),
    [
        ("ALICE", ["alice"]),
        ("alice smith", ["  Alice   Smith  "]),
        ("alice smith", ["Alice Smith", "ALICE  SMITH"]),
    ],
)
def test_first_candidate_equal_after_normalisation_wins_with_its_own_casing(
    name: str, candidates: list[str]
) -> None:
    result = ExactMatchResolver().resolve(
        name, NodeType.PERSON, candidate_names=["Bob", *candidates]
    )

    assert result.match_type == "exact"
    assert result.canonical_name == candidates[0]
    assert result.original_name == name
    assert result.confidence == 1.0


@pytest.mark.parametrize("candidates", [[], ["Bob", "Alice Smith"]])
def test_no_equal_candidate_is_a_miss(candidates: list[str]) -> None:
    result = ExactMatchResolver().resolve(
        "ALICE", NodeType.PERSON, candidate_names=candidates
    )

    assert result.match_type == "none"
    assert result.confidence == 0.0
    assert result.canonical_name == "ALICE"
