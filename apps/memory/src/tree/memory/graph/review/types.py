"""Types of the human review API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from tree.entities.memory import NodeType
from tree.memory.graph.dedup import MergeStrategy


__all__ = [
    "MergeStrategy",
    "PendingDuplicate",
    "ReviewDecision",
    "ReviewResult",
]


@dataclass(frozen=True)
class PendingDuplicate:
    """A pending SAME_AS edge with the names of its two nodes.

    ``similarity_score`` is the score at the time of flagging.
    """

    source_node_id: str
    target_node_id: str
    source_name: str
    target_name: str
    entity_type: NodeType
    similarity_score: float
    match_type: Literal["embedding", "fuzzy", "both"]
    flagged_at: datetime
    edge_id: str


class ReviewDecision(StrEnum):
    CONFIRM = "confirm"
    REJECT = "reject"


@dataclass
class ReviewResult:
    """Outcome of one review.

    A reject leaves the winner, the loser and the strategy as ``None``.
    ``edges_transferred`` also counts the edges dropped because they would
    link the winner to itself.
    """

    decision: ReviewDecision
    winner_node_id: str | None
    loser_node_id: str | None
    applied_strategy: MergeStrategy | None
    edges_transferred: int
    same_as_edge_id: str
