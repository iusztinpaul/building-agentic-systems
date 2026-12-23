"""Decide whether an entity duplicates an existing node.

This module never writes to MongoDB.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from beanie import PydanticObjectId

from tree.entities.memory import EdgeType, MEMORY_COLLECTION, NodeType
from tree.memory.graph.resolution.types import _normalize

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase


logger = logging.getLogger(__name__)


_VECTOR_INDEX_NAME = "vector_index"


class MergeStrategy(StrEnum):
    """How a duplicate is merged into the existing node."""

    KEEP_PRIMARY = "keep_primary"
    MERGE_PROPERTIES = "merge_properties"
    KEEP_ALIASES = "keep_aliases"


@dataclass
class DeduplicationConfig:
    """Settings of :func:`dedupe_entity`.

    ``auto_merge_threshold`` and ``flag_threshold`` are on the raw cosine
    scale, not on the Atlas score scale.
    """

    enabled: bool = True
    auto_merge_threshold: float = 0.95
    flag_threshold: float = 0.85
    use_fuzzy_matching: bool = True
    fuzzy_threshold: float = 0.90
    max_candidates: int = 10
    match_same_type_only: bool = True
    merge_strategy: MergeStrategy = MergeStrategy.KEEP_PRIMARY

    def __post_init__(self) -> None:
        if not 0.0 <= self.auto_merge_threshold <= 1.0:
            raise ValueError(
                "DeduplicationConfig.auto_merge_threshold must be in [0.0, 1.0]; "
                f"got {self.auto_merge_threshold!r}."
            )
        if not 0.0 <= self.flag_threshold <= 1.0:
            raise ValueError(
                "DeduplicationConfig.flag_threshold must be in [0.0, 1.0]; "
                f"got {self.flag_threshold!r}."
            )
        if self.auto_merge_threshold <= self.flag_threshold:
            raise ValueError(
                "DeduplicationConfig.auto_merge_threshold must be strictly greater "
                "than DeduplicationConfig.flag_threshold; "
                f"got auto_merge_threshold={self.auto_merge_threshold!r}, "
                f"flag_threshold={self.flag_threshold!r}."
            )
        if not 0.0 <= self.fuzzy_threshold <= 1.0:
            raise ValueError(
                "DeduplicationConfig.fuzzy_threshold must be in [0.0, 1.0]; "
                f"got {self.fuzzy_threshold!r}."
            )
        if self.max_candidates <= 0:
            raise ValueError(
                "DeduplicationConfig.max_candidates must be a positive integer; "
                f"got {self.max_candidates!r}."
            )


@dataclass
class DeduplicationResult:
    """Outcome of :func:`dedupe_entity`.

    Only ``add_entity`` sets ``applied_strategy``, after it merges.
    """

    action: Literal["none", "merged", "flagged"]
    matched_node_id: str | None = None
    matched_node_name: str | None = None
    similarity_score: float = 0.0
    match_type: Literal["embedding", "fuzzy", "both"] | None = None
    applied_strategy: MergeStrategy | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)


async def dedupe_entity(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    name: str,
    entity_type: NodeType,
    embedding: list[float],
    config: DeduplicationConfig,
    incoming_node_id: str | None = None,
) -> DeduplicationResult:
    """Decide whether ``name`` is a duplicate of an existing node.

    ``incoming_node_id`` drops the candidates that a human rejected as
    duplicates of that node. It does not drop the node itself, so the caller
    must handle a match on its own ``_id``. A failed vector search counts as
    no duplicate.
    """

    if not config.enabled:
        return DeduplicationResult(action="none")

    collection = database[MEMORY_COLLECTION]
    pipeline = _build_pipeline(
        user_id=user_id,
        entity_type=entity_type,
        embedding=embedding,
        config=config,
        incoming_node_id=incoming_node_id,
    )

    candidates: list[dict[str, Any]] = []
    try:
        cursor = await collection.aggregate(pipeline)
        async for doc in cursor:
            candidates.append(doc)
    except Exception:
        logger.warning(
            "dedupe_entity: $vectorSearch failed; treating as no candidates",
            exc_info=True,
        )
        return DeduplicationResult(action="none")

    if not candidates:
        return DeduplicationResult(action="none")

    return decide_from_candidates(name=name, candidates=candidates, config=config)


def decide_from_candidates(
    *,
    name: str,
    candidates: list[dict[str, Any]],
    config: DeduplicationConfig,
    exclude_ids: frozenset[str] | set[str] | None = None,
) -> DeduplicationResult:
    """Re-rank ``candidates`` and return the decision for the best one.

    Every candidate is scored, because a strong fuzzy match can beat a higher
    vector score. A candidate that passes ``fuzzy_threshold`` is scored only
    on the mean of its two scores. Atlas returns ``(1 + cos) / 2``, which is
    converted back to raw cosine.

    ``exclude_ids`` skips candidates such as the node that is being checked.
    The result still lists them in ``candidates``.
    """

    excluded = exclude_ids or frozenset()
    best_match: dict[str, Any] | None = None
    best_score: float = 0.0
    best_match_type: Literal["embedding", "both"] = "embedding"

    for candidate in candidates:
        if str(candidate.get("_id")) in excluded:
            continue

        raw_atlas_score = float(candidate.get("similarity_score", 0.0))
        semantic_score = 2.0 * raw_atlas_score - 1.0
        semantic_score = max(-1.0, min(1.0, semantic_score))

        if config.use_fuzzy_matching:
            fuzzy_score = _fuzzy_score(name, candidate)
            if fuzzy_score is not None and fuzzy_score >= config.fuzzy_threshold:
                combined = (semantic_score + fuzzy_score) / 2.0
                if combined > best_score:
                    best_score = combined
                    best_match = candidate
                    best_match_type = "both"
                continue

        if semantic_score > best_score:
            best_score = semantic_score
            best_match = candidate
            best_match_type = "embedding"

    if best_match is None:
        return DeduplicationResult(action="none", candidates=candidates)

    if best_score >= config.auto_merge_threshold:
        action: Literal["none", "merged", "flagged"] = "merged"
    elif best_score >= config.flag_threshold:
        action = "flagged"
    else:
        return DeduplicationResult(
            action="none",
            candidates=candidates,
        )

    return DeduplicationResult(
        action=action,
        matched_node_id=str(best_match.get("_id")),
        matched_node_name=best_match.get("name"),
        similarity_score=best_score,
        match_type=best_match_type,
        candidates=candidates,
    )


def _build_pipeline(
    *,
    user_id: PydanticObjectId,
    entity_type: NodeType,
    embedding: list[float],
    config: DeduplicationConfig,
    incoming_node_id: str | None,
) -> list[dict[str, Any]]:
    """Build the vector search and the filters on its results.

    Tombstones are filtered after the search. A live node has ``merged_into``
    absent or null, and ``$vectorSearch`` cannot filter on null.
    """

    vector_filter: dict[str, Any] = {"user_id": user_id, "kind": "node"}
    if config.match_same_type_only:
        vector_filter["type"] = entity_type.value

    pipeline: list[dict[str, Any]] = [
        {
            "$vectorSearch": {
                "index": _VECTOR_INDEX_NAME,
                "path": "embedding",
                "queryVector": embedding,
                "numCandidates": max(100, config.max_candidates * 10),
                "limit": config.max_candidates,
                "filter": vector_filter,
            }
        },
        {"$addFields": {"similarity_score": {"$meta": "vectorSearchScore"}}},
        {
            "$match": {
                "$or": [
                    {"merged_into": {"$exists": False}},
                    {"merged_into": None},
                    {"merged_into": ""},
                ]
            }
        },
    ]

    if incoming_node_id is not None:
        pipeline.extend(
            [
                {
                    "$lookup": {
                        "from": MEMORY_COLLECTION,
                        "let": {"candidate_id": "$_id"},
                        "pipeline": [
                            {
                                "$match": {
                                    "user_id": user_id,
                                    "kind": "edge",
                                    "type": EdgeType.SAME_AS.value,
                                    "properties.status": "rejected",
                                    "$expr": {
                                        "$or": [
                                            {
                                                "$and": [
                                                    {
                                                        "$eq": [
                                                            "$source_node_id",
                                                            incoming_node_id,
                                                        ]
                                                    },
                                                    {
                                                        "$eq": [
                                                            "$target_node_id",
                                                            "$$candidate_id",
                                                        ]
                                                    },
                                                ]
                                            },
                                            {
                                                "$and": [
                                                    {
                                                        "$eq": [
                                                            "$source_node_id",
                                                            "$$candidate_id",
                                                        ]
                                                    },
                                                    {
                                                        "$eq": [
                                                            "$target_node_id",
                                                            incoming_node_id,
                                                        ]
                                                    },
                                                ]
                                            },
                                        ]
                                    },
                                }
                            },
                            {"$limit": 1},
                        ],
                        "as": "_rejected_edges",
                    }
                },
                {"$match": {"_rejected_edges": {"$size": 0}}},
                {"$project": {"_rejected_edges": 0}},
            ]
        )

    return pipeline


def _fuzzy_score(name: str, candidate: dict[str, Any]) -> float | None:
    """Return the best fuzzy ratio in ``[0, 1]`` over the candidate's names.

    Some nodes keep their aliases in ``properties.aliases``. Dedup uses
    ``ratio`` on purpose, while the resolver uses ``token_sort_ratio``.
    """

    try:
        from rapidfuzz import fuzz
    except ImportError:  # pragma: no cover
        return None

    normalized_input = _normalize(name)
    surfaces: list[str] = []

    candidate_name = candidate.get("name")
    if candidate_name:
        surfaces.append(str(candidate_name))

    canonical_name = candidate.get("canonical_name")
    if canonical_name:
        surfaces.append(str(canonical_name))

    aliases = candidate.get("aliases") or []
    if not aliases:
        aliases = (candidate.get("properties") or {}).get("aliases", [])
    surfaces.extend(str(alias) for alias in aliases if alias)

    seen: set[str] = set()
    unique_surfaces: list[str] = []
    for surface in surfaces:
        if surface not in seen:
            seen.add(surface)
            unique_surfaces.append(surface)

    if not unique_surfaces:
        return None

    best = 0.0
    for surface in unique_surfaces:
        score = fuzz.ratio(normalized_input, _normalize(surface)) / 100.0
        if score > best:
            best = score
    return best
