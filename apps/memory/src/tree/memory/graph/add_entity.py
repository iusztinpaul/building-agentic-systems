"""Write one entity to the graph as a new node or merged into an existing one.

Every node write is one aggregation-pipeline update with no read in Python, so
concurrent writers do not overwrite each other.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from beanie import PydanticObjectId
from bson import ObjectId

from tree.entities.memory import (
    EdgeType,
    ExtractorInfo,
    MEMORY_COLLECTION,
    NodeType,
    to_stored_vector,
    build_edge_id,
    build_node_id,
)
from tree.memory.rag.embedding_text import (
    _embed_chunk_resilient,
    prospective_entity_embedding_text,
)
from tree.memory.graph.dedup import (
    DeduplicationConfig,
    DeduplicationResult,
    MergeStrategy,
    dedupe_entity,
)
from tree.memory.graph.resolution.composite import CompositeResolver
from tree.memory.graph.resolution.types import ResolvedEntity, _normalize
from tree.models.base import BaseEmbeddingModel

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase


logger = logging.getLogger(__name__)


_MAX_ALIASES = 50
_MAX_SOURCES = 500


async def add_entity(
    *,
    database: AsyncDatabase,
    embedding_model: BaseEmbeddingModel,
    resolver: CompositeResolver,
    user_id: PydanticObjectId,
    name: str,
    entity_type: NodeType,
    properties: dict[str, Any],
    source_id: PydanticObjectId,
    dedup_config: DeduplicationConfig,
    resolve: bool = True,
    deduplicate: bool = True,
    candidate_names: Sequence[str] | None = None,
    candidate_aliases: Mapping[str, list[str]] | None = None,
    subtype: str | None = None,
    extractor: ExtractorInfo | None = None,
) -> tuple[str, ResolvedEntity, DeduplicationResult]:
    """Resolve, dedupe, and upsert one entity.

    Returns ``(target_node_id, resolved, dedup_result)``. ``target_node_id`` is
    the matched node after a merge, else the entity's own node. A flagged match
    also gets a pending ``SAME_AS`` edge for human review.

    The vector that searches for duplicates is also the vector the new node
    stores, so its **Embedding role** is ``document``. A text that the
    embedding provider rejects leaves the node without a vector.
    """

    if not name or not name.strip():
        raise ValueError("add_entity: name must be a non-empty string")

    incoming_confidence = properties.get("confidence")
    if incoming_confidence is not None and not 0.0 <= float(incoming_confidence) <= 1.0:
        raise ValueError(
            f"add_entity: properties['confidence'] must be in [0.0, 1.0]; "
            f"got {incoming_confidence!r}"
        )

    collection = database[MEMORY_COLLECTION]
    now = datetime.now(tz=UTC)
    normalized = _normalize(name)
    prospective_id = build_node_id(user_id, entity_type, normalized)

    if not resolve and not deduplicate:
        resolved = ResolvedEntity(
            original_name=name,
            canonical_name=name,
            entity_type=entity_type,
            confidence=1.0,
            match_type="none",
        )
        dedup_result = DeduplicationResult(action="none")
        await _upsert_node(
            collection=collection,
            node_id=prospective_id,
            user_id=user_id,
            entity_type=entity_type,
            subtype=subtype,
            name=name,
            canonical_name=name,
            properties=properties,
            embedding=None,
            confidence=1.0,
            source_id=source_id,
            now=now,
            extractor=extractor,
        )
        return prospective_id, resolved, dedup_result

    if resolve:
        resolved = await resolver.resolve(
            name,
            entity_type,
            list(candidate_names or []),
            candidate_aliases,
        )
    else:
        resolved = ResolvedEntity(
            original_name=name,
            canonical_name=name,
            entity_type=entity_type,
            confidence=1.0,
            match_type="none",
        )

    embedding: list[float] = []
    if deduplicate and dedup_config.enabled:
        embeddable_text = prospective_entity_embedding_text(
            entity_type=entity_type,
            name=name,
            canonical_name=resolved.canonical_name,
            properties=properties,
        )
        embedded = await _embed_chunk_resilient(
            embedding_model, [embeddable_text], input_type="document"
        )
        embedding = embedded[0] if embedded else []
        raw_result = await dedupe_entity(
            database=database,
            user_id=user_id,
            name=name,
            entity_type=entity_type,
            embedding=embedding,
            config=dedup_config,
            incoming_node_id=prospective_id,
        )
        dedup_result = _filter_self_match(raw_result, prospective_id)
    else:
        dedup_result = DeduplicationResult(action="none")

    if dedup_result.action == "merged":
        assert dedup_result.matched_node_id is not None  # noqa: S101
        target_id = dedup_result.matched_node_id
        await _apply_merge(
            collection=collection,
            target_id=target_id,
            entity_type=entity_type,
            incoming_name=name,
            incoming_properties=properties,
            source_id=source_id,
            strategy=dedup_config.merge_strategy,
            now=now,
        )
        dedup_result.applied_strategy = dedup_config.merge_strategy
        return target_id, resolved, dedup_result

    target_id = prospective_id
    await _upsert_node(
        collection=collection,
        node_id=target_id,
        user_id=user_id,
        entity_type=entity_type,
        subtype=subtype,
        name=name,
        canonical_name=resolved.canonical_name,
        properties=properties,
        embedding=embedding or None,
        confidence=resolved.confidence if resolved.match_type != "none" else 1.0,
        source_id=source_id,
        now=now,
        extractor=extractor,
    )

    if dedup_result.action == "flagged":
        assert dedup_result.matched_node_id is not None  # noqa: S101
        await _upsert_pending_same_as_edge(
            collection=collection,
            user_id=user_id,
            source_node_id=target_id,
            source_type=entity_type,
            target_node_id=dedup_result.matched_node_id,
            target_type=entity_type,
            confidence=dedup_result.similarity_score,
            match_type=dedup_result.match_type or "embedding",
            now=now,
        )

    return target_id, resolved, dedup_result


async def _upsert_node(
    *,
    collection: Any,
    node_id: str,
    user_id: PydanticObjectId,
    entity_type: NodeType,
    name: str,
    canonical_name: str,
    properties: dict[str, Any],
    embedding: list[float] | None,
    confidence: float,
    source_id: PydanticObjectId,
    now: datetime,
    subtype: str | None = None,
    extractor: ExtractorInfo | None = None,
) -> None:
    """Insert a node, or refresh the one at ``node_id``.

    An existing row keeps its ``aliases``, ``confidence``, ``created_at``, and
    ``embedding``. ``aliases`` and ``confidence`` are top-level fields of a
    node, so they are left out of ``properties``.
    """

    user_props = {
        k: v for k, v in properties.items() if k not in {"aliases", "confidence"}
    }

    set_stage: dict[str, Any] = {
        "user_id": user_id,
        "kind": "node",
        "type": entity_type.value,
        "subtype": subtype,
        "name": name,
        "canonical_name": canonical_name,
        "properties": {
            "$mergeObjects": [
                {"$ifNull": ["$properties", {}]},
                user_props,
            ]
        },
        "aliases": {"$ifNull": ["$aliases", []]},
        "confidence": {"$ifNull": ["$confidence", confidence]},
        "sources": _sources_union_expr(source_id),
        "created_at": {"$ifNull": ["$created_at", now]},
        "updated_at": now,
    }
    if embedding:
        set_stage["embedding"] = {
            "$ifNull": ["$embedding", to_stored_vector(embedding)]
        }
    if extractor is not None:
        set_stage["extractor"] = extractor.model_dump()

    await collection.update_one(
        {"_id": node_id},
        [{"$set": set_stage}],
        upsert=True,
    )


async def _apply_merge(
    *,
    collection: Any,
    target_id: str,
    entity_type: NodeType,
    incoming_name: str,
    incoming_properties: dict[str, Any],
    source_id: ObjectId | None,
    strategy: MergeStrategy,
    now: datetime,
) -> None:
    """Merge an incoming entity into the node ``target_id``.

    ``source_id`` is ``None`` when the merged entity has no provenance.
    """

    incoming_confidence_raw = incoming_properties.get("confidence")
    incoming_confidence = (
        float(incoming_confidence_raw) if incoming_confidence_raw is not None else None
    )

    if strategy is MergeStrategy.KEEP_PRIMARY:
        pipeline = _merge_keep_primary(
            incoming_name=incoming_name,
            incoming_confidence=incoming_confidence,
            source_id=source_id,
            now=now,
        )
    elif strategy is MergeStrategy.MERGE_PROPERTIES:
        pipeline = _merge_properties(
            incoming_name=incoming_name,
            incoming_properties=incoming_properties,
            incoming_confidence=incoming_confidence,
            source_id=source_id,
            now=now,
        )
    elif strategy is MergeStrategy.KEEP_ALIASES:
        pipeline = _merge_keep_aliases(
            incoming_name=incoming_name,
            source_id=source_id,
            now=now,
        )
    else:  # pragma: no cover
        raise ValueError(f"Unknown merge strategy: {strategy!r}")

    pipeline[0]["$set"].setdefault("type", entity_type.value)

    await collection.update_one({"_id": target_id}, pipeline)


def _merge_keep_primary(
    *,
    incoming_name: str,
    incoming_confidence: float | None,
    source_id: ObjectId | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """Add the alias and the source, and discard the incoming properties.

    A confirmed alias can only raise ``confidence``.
    """

    set_stage: dict[str, Any] = {
        "aliases": _aliases_append_expr(incoming_name),
        **_sources_union_stage(source_id),
        "updated_at": now,
    }
    if incoming_confidence is not None:
        set_stage["confidence"] = {
            "$max": [
                {"$ifNull": ["$confidence", 0.0]},
                incoming_confidence,
            ]
        }
    return [{"$set": set_stage}]


def _merge_properties(
    *,
    incoming_name: str,
    incoming_properties: dict[str, Any],
    incoming_confidence: float | None,
    source_id: ObjectId | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """Do what ``_merge_keep_primary`` does and also merge the properties."""

    user_props = {
        k: v
        for k, v in incoming_properties.items()
        if k not in {"aliases", "confidence"}
    }

    per_key_expressions: list[dict[str, Any]] = []
    for key, incoming_value in user_props.items():
        existing = {
            "$getField": {"field": key, "input": {"$ifNull": ["$properties", {}]}}
        }
        merged_value = _per_key_merge_expr(existing, incoming_value)
        per_key_expressions.append({key: merged_value})

    if per_key_expressions:
        merged_properties_expr: Any = {
            "$mergeObjects": [
                {"$ifNull": ["$properties", {}]},
                *per_key_expressions,
            ]
        }
    else:
        merged_properties_expr = {"$ifNull": ["$properties", {}]}

    set_stage: dict[str, Any] = {
        "aliases": _aliases_append_expr(incoming_name),
        **_sources_union_stage(source_id),
        "properties": merged_properties_expr,
        "updated_at": now,
    }
    if incoming_confidence is not None:
        set_stage["confidence"] = {
            "$max": [
                {"$ifNull": ["$confidence", 0.0]},
                incoming_confidence,
            ]
        }
    return [{"$set": set_stage}]


def _merge_keep_aliases(
    *,
    incoming_name: str,
    source_id: ObjectId | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """Add the alias and the source, and leave every other field as it is."""

    set_stage: dict[str, Any] = {
        "aliases": _aliases_append_expr(incoming_name),
        **_sources_union_stage(source_id),
        "updated_at": now,
    }
    return [{"$set": set_stage}]


def _per_key_merge_expr(existing_expr: Any, incoming_value: Any) -> dict[str, Any]:
    """Return the expression that merges one property.

    The incoming value fills a missing property. The longer of two strings
    wins. Two lists are united. In every other case the existing value wins.
    ``$literal`` stops MongoDB from reading a nested value as an expression.
    """

    incoming_literal = {"$literal": incoming_value}

    if isinstance(incoming_value, str):
        existing_is_string = {"$eq": [{"$type": existing_expr}, "string"]}
        existing_missing = {"$in": [{"$type": existing_expr}, ["missing", "null"]]}
        return {
            "$cond": {
                "if": existing_missing,
                "then": incoming_literal,
                "else": {
                    "$cond": {
                        "if": existing_is_string,
                        "then": {
                            "$cond": {
                                "if": {
                                    "$gt": [
                                        {"$strLenCP": incoming_literal},
                                        {"$strLenCP": existing_expr},
                                    ]
                                },
                                "then": incoming_literal,
                                "else": existing_expr,
                            }
                        },
                        "else": existing_expr,
                    }
                },
            }
        }

    if isinstance(incoming_value, list):
        existing_is_array = {"$eq": [{"$type": existing_expr}, "array"]}
        existing_missing = {"$in": [{"$type": existing_expr}, ["missing", "null"]]}
        return {
            "$cond": {
                "if": existing_missing,
                "then": incoming_literal,
                "else": {
                    "$cond": {
                        "if": existing_is_array,
                        "then": {"$setUnion": [existing_expr, incoming_literal]},
                        "else": existing_expr,
                    }
                },
            }
        }

    existing_missing = {"$in": [{"$type": existing_expr}, ["missing", "null"]]}
    return {
        "$cond": {
            "if": existing_missing,
            "then": incoming_literal,
            "else": existing_expr,
        }
    }


def _aliases_append_expr(incoming_name: str) -> dict[str, Any]:
    return {
        "$slice": [
            {
                "$setUnion": [
                    {"$ifNull": ["$aliases", []]},
                    [incoming_name],
                ]
            },
            _MAX_ALIASES,
        ]
    }


def _sources_union_stage(source_id: ObjectId | None) -> dict[str, Any]:
    return {} if source_id is None else {"sources": _sources_union_expr(source_id)}


def _sources_union_expr(source_id: ObjectId) -> dict[str, Any]:
    """Return the expression that adds ``source_id`` to ``sources``.

    MongoDB never matches an ObjectId against its hex string. A string in
    ``sources`` would hide the row from every read that filters by ObjectId.
    """
    if not isinstance(source_id, ObjectId):
        raise TypeError(
            f"sources holds Document ObjectIds only; got {type(source_id).__name__} "
            f"{source_id!r}"
        )
    return {
        "$slice": [
            {
                "$setUnion": [
                    {"$ifNull": ["$sources", []]},
                    [source_id],
                ]
            },
            _MAX_SOURCES,
        ]
    }


async def _upsert_pending_same_as_edge(
    *,
    collection: Any,
    user_id: PydanticObjectId,
    source_node_id: str,
    source_type: NodeType,
    target_node_id: str,
    target_type: NodeType,
    confidence: float,
    match_type: str,
    now: datetime,
) -> None:
    """Upsert a pending ``SAME_AS`` edge.

    ``status`` is set only on insert, so a pair that a human has reviewed does
    not go back to pending.
    """

    edge_id = build_edge_id(source_node_id, EdgeType.SAME_AS, target_node_id)
    await collection.update_one(
        {"_id": edge_id},
        {
            "$setOnInsert": {
                "user_id": user_id,
                "kind": "edge",
                "type": EdgeType.SAME_AS.value,
                "source_node_id": source_node_id,
                "source_type": source_type.value,
                "target_node_id": target_node_id,
                "target_type": target_type.value,
                "properties.status": "pending",
                "properties.created_at": now,
                "created_at": now,
                "sources": [],
            },
            "$set": {
                "properties.confidence": confidence,
                "properties.match_type": match_type,
                "updated_at": now,
            },
        },
        upsert=True,
    )


def _filter_self_match(
    result: DeduplicationResult, prospective_id: str
) -> DeduplicationResult:
    """Turn a match on the entity's own row into ``action="none"``.

    An entity matches itself when its document is ingested again. The other
    candidates are not considered, so the entity updates its own row.
    """

    if result.action == "none" or result.matched_node_id != prospective_id:
        return result

    for cand in result.candidates:
        if str(cand.get("_id")) == prospective_id:
            continue
        break

    return DeduplicationResult(
        action="none",
        candidates=result.candidates,
    )
