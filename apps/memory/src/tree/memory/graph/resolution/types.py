"""Result types and name normalization shared by the resolvers."""

from typing import Literal

from pydantic import BaseModel, Field

from tree.entities.memory import NodeType


def _normalize(name: str) -> str:
    """Lowercase ``name`` and collapse its whitespace.

    Resolvers compare names in this form, and node ids are built from it.
    """

    return " ".join(name.strip().lower().split())


class ResolvedEntity(BaseModel):
    """Result of a resolver.

    Without a match, ``match_type`` is ``"none"``, ``confidence`` is 0 and
    ``canonical_name`` is the input name.
    """

    original_name: str
    canonical_name: str
    entity_type: NodeType
    confidence: float
    match_type: Literal["alias", "exact", "fuzzy", "semantic", "batch", "none"]
    merged_from: list[str] = Field(default_factory=list)


class ResolutionMatch(BaseModel):
    candidate_name: str
    similarity_score: float
    match_type: Literal["alias", "exact", "fuzzy", "semantic"]
