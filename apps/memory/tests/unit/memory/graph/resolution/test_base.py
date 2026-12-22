from __future__ import annotations

from tree.entities.memory import NodeType
from tree.memory.graph.resolution import ExactMatchResolver


def test_resolve_batch_shares_a_one_shot_candidate_iterable_across_inputs() -> None:
    """Callers pass ``(row["name"] for row in cursor)``, which empties after one pass."""

    results = ExactMatchResolver().resolve_batch(
        [
            ("bob", NodeType.PERSON),
            ("ghost", NodeType.PERSON),
            ("alice", NodeType.PERSON),
        ],
        (name for name in ["Alice", "Bob"]),
    )

    assert [(r.canonical_name, r.match_type) for r in results] == [
        ("Bob", "exact"),
        ("ghost", "none"),
        ("Alice", "exact"),
    ]
