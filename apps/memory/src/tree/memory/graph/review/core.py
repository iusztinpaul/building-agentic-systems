"""List, confirm and reject the duplicate pairs that dedup flagged."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from beanie import PydanticObjectId

from tree.entities.memory import (
    EdgeType,
    MEMORY_COLLECTION,
    NodeType,
    build_edge_id,
)
from tree.memory.graph.add_entity import _apply_merge
from tree.memory.graph.review.types import (
    MergeStrategy,
    PendingDuplicate,
    ReviewDecision,
    ReviewResult,
)

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase


logger = logging.getLogger(__name__)


async def find_pending_duplicates(
    database: AsyncDatabase,
    *,
    user_id: PydanticObjectId,
    entity_type: NodeType | None = None,
    limit: int = 50,
) -> list[PendingDuplicate]:
    """List the pending SAME_AS pairs of a user, most similar first.

    ``entity_type`` is checked on the source node only, because dedup links
    nodes of the same type.
    """

    if limit <= 0:
        return []

    collection = database[MEMORY_COLLECTION]
    pipeline: list[dict[str, Any]] = [
        {
            "$match": {
                "user_id": user_id,
                "kind": "edge",
                "type": EdgeType.SAME_AS.value,
                "properties.status": "pending",
            }
        },
        {"$sort": {"properties.confidence": -1, "_id": 1}},
        {"$limit": limit},
        {
            "$lookup": {
                "from": MEMORY_COLLECTION,
                "let": {"src_id": "$source_node_id"},
                "pipeline": [
                    {
                        "$match": {
                            "$expr": {"$eq": ["$_id", "$$src_id"]},
                            "user_id": user_id,
                        }
                    }
                ],
                "as": "_source_node",
            }
        },
        {
            "$lookup": {
                "from": MEMORY_COLLECTION,
                "let": {"tgt_id": "$target_node_id"},
                "pipeline": [
                    {
                        "$match": {
                            "$expr": {"$eq": ["$_id", "$$tgt_id"]},
                            "user_id": user_id,
                        }
                    }
                ],
                "as": "_target_node",
            }
        },
        {
            "$match": {
                "_source_node": {"$ne": []},
                "_target_node": {"$ne": []},
            }
        },
    ]

    if entity_type is not None:
        pipeline.append(
            {
                "$match": {
                    "_source_node.0.type": entity_type.value,
                }
            }
        )

    cursor = await collection.aggregate(pipeline)
    rows: list[PendingDuplicate] = []
    async for doc in cursor:
        source_node = doc["_source_node"][0]
        target_node = doc["_target_node"][0]
        props = doc.get("properties") or {}

        match_type_raw = props.get("match_type") or "embedding"
        match_type = cast("str", match_type_raw)
        if match_type not in {"embedding", "fuzzy", "both"}:
            match_type = "embedding"

        flagged_at = props.get("created_at") or doc.get("created_at")
        if flagged_at is None:
            flagged_at = datetime.now(tz=UTC)

        source_type_raw = source_node.get("type") or doc.get("source_type")
        node_type = NodeType(source_type_raw)

        rows.append(
            PendingDuplicate(
                source_node_id=str(doc["source_node_id"]),
                target_node_id=str(doc["target_node_id"]),
                source_name=str(source_node.get("name") or doc["source_node_id"]),
                target_name=str(target_node.get("name") or doc["target_node_id"]),
                entity_type=node_type,
                similarity_score=float(props.get("confidence", 0.0)),
                match_type=cast("Any", match_type),
                flagged_at=flagged_at,
                edge_id=str(doc["_id"]),
            )
        )

    return rows


async def get_same_as_cluster(
    database: AsyncDatabase,
    node_id: str,
    *,
    user_id: PydanticObjectId,
) -> set[str]:
    """Return ``node_id`` and every node one SAME_AS edge away from it.

    The status of the edge is ignored, so rejected pairs count too.
    """

    collection = database[MEMORY_COLLECTION]
    cluster: set[str] = {node_id}

    cursor = collection.find(
        {
            "user_id": user_id,
            "kind": "edge",
            "type": EdgeType.SAME_AS.value,
            "$or": [
                {"source_node_id": node_id},
                {"target_node_id": node_id},
            ],
        },
        {"source_node_id": 1, "target_node_id": 1},
    )
    async for doc in cursor:
        src = doc.get("source_node_id")
        tgt = doc.get("target_node_id")
        if src and src != node_id:
            cluster.add(str(src))
        if tgt and tgt != node_id:
            cluster.add(str(tgt))

    return cluster


async def review_duplicate(
    database: AsyncDatabase,
    *,
    user_id: PydanticObjectId,
    source_node_id: str,
    target_node_id: str,
    decision: ReviewDecision,
    reviewed_by: str,
    merge_strategy: MergeStrategy = MergeStrategy.KEEP_PRIMARY,
) -> ReviewResult:
    """Confirm or reject the SAME_AS pair of two nodes, in either order.

    A confirm treats the loser as an incoming entity, so it merges through the
    same strategies as the write path. The loser stays in the collection with
    ``merged_into`` set, which hides it from later dedup searches. A reject
    only marks the edge, and ``dedupe_entity`` then skips the pair.

    Repeating a decision is safe. A second confirm returns the stored result
    without merging again.

    Args:
        reviewed_by: Free-form reviewer id, such as an email or an agent name.
        merge_strategy: Ignored on a reject.

    Raises:
        ValueError: The user has no such edge, a node is missing, or the pair
            already has the opposite decision.
    """

    collection = database[MEMORY_COLLECTION]
    now = datetime.now(tz=UTC)

    edge_doc = await collection.find_one(
        {
            "user_id": user_id,
            "kind": "edge",
            "type": EdgeType.SAME_AS.value,
            "$or": [
                {
                    "source_node_id": source_node_id,
                    "target_node_id": target_node_id,
                },
                {
                    "source_node_id": target_node_id,
                    "target_node_id": source_node_id,
                },
            ],
        }
    )
    if edge_doc is None:
        raise ValueError(
            f"review_duplicate: no SAME_AS edge between "
            f"{source_node_id!r} and {target_node_id!r}"
        )

    edge_id = str(edge_doc["_id"])
    current_status = (edge_doc.get("properties") or {}).get("status")

    if decision is ReviewDecision.REJECT:
        return await _handle_reject(
            collection=collection,
            user_id=user_id,
            edge_id=edge_id,
            current_status=current_status,
            reviewed_by=reviewed_by,
            now=now,
        )

    return await _handle_confirm(
        collection=collection,
        user_id=user_id,
        edge_doc=edge_doc,
        edge_id=edge_id,
        current_status=current_status,
        reviewed_by=reviewed_by,
        merge_strategy=merge_strategy,
        now=now,
    )


async def _handle_reject(
    *,
    collection: Any,
    user_id: PydanticObjectId,
    edge_id: str,
    current_status: str | None,
    reviewed_by: str,
    now: datetime,
) -> ReviewResult:
    if current_status == "confirmed":
        raise ValueError(
            f"SAME_AS pair {edge_id!r} is already in terminal state "
            f"{current_status!r}; cannot transition to 'reject'"
        )

    await collection.update_one(
        {"_id": edge_id, "user_id": user_id},
        {
            "$set": {
                "properties.status": "rejected",
                "properties.reviewed_by": reviewed_by,
                "properties.reviewed_at": now,
                "properties.updated_at": now,
                "updated_at": now,
            }
        },
    )

    return ReviewResult(
        decision=ReviewDecision.REJECT,
        winner_node_id=None,
        loser_node_id=None,
        applied_strategy=None,
        edges_transferred=0,
        same_as_edge_id=edge_id,
    )


async def _handle_confirm(
    *,
    collection: Any,
    user_id: PydanticObjectId,
    edge_doc: dict[str, Any],
    edge_id: str,
    current_status: str | None,
    reviewed_by: str,
    merge_strategy: MergeStrategy,
    now: datetime,
) -> ReviewResult:
    if current_status == "rejected":
        raise ValueError(
            f"SAME_AS pair {edge_id!r} is already in terminal state "
            f"{current_status!r}; cannot transition to 'confirm'"
        )

    src_id = str(edge_doc["source_node_id"])
    tgt_id = str(edge_doc["target_node_id"])

    if current_status == "confirmed":
        return _build_idempotent_confirm_result(edge_doc=edge_doc, edge_id=edge_id)

    src_node = await collection.find_one({"_id": src_id, "user_id": user_id})
    tgt_node = await collection.find_one({"_id": tgt_id, "user_id": user_id})
    if src_node is None or tgt_node is None:
        raise ValueError(
            f"review_duplicate: cannot confirm — one or both endpoint "
            f"nodes missing (source={src_id!r}, target={tgt_id!r})"
        )

    winner, loser = _decide_winner(src_node, tgt_node)
    winner_id = str(winner["_id"])
    loser_id = str(loser["_id"])

    winner_type_raw = (
        winner.get("type") or edge_doc.get("source_type") or edge_doc.get("target_type")
    )
    entity_type = NodeType(winner_type_raw)

    loser_name = str(loser.get("name") or loser_id)
    loser_properties: dict[str, Any] = dict(loser.get("properties") or {})
    loser_sources = loser.get("sources") or []
    loser_confidence = loser.get("confidence")
    if loser_confidence is not None and "confidence" not in loser_properties:
        loser_properties["confidence"] = loser_confidence

    await _apply_merge(
        collection=collection,
        target_id=winner_id,
        entity_type=entity_type,
        incoming_name=loser_name,
        incoming_properties=loser_properties,
        source_id=loser_sources[0] if loser_sources else None,
        strategy=merge_strategy,
        now=now,
    )

    if len(loser_sources) > 1:
        await collection.update_one(
            {"_id": winner_id, "user_id": user_id},
            [
                {
                    "$set": {
                        "sources": {
                            "$setUnion": [
                                {"$ifNull": ["$sources", []]},
                                list(loser_sources),
                            ]
                        },
                        "updated_at": now,
                    }
                }
            ],
        )

    edges_transferred = await _transfer_edges(
        collection=collection,
        user_id=user_id,
        loser_id=loser_id,
        winner_id=winner_id,
        audit_edge_id=edge_id,
        now=now,
    )

    await collection.update_one(
        {"_id": loser_id, "user_id": user_id},
        {
            "$set": {
                "merged_into": winner_id,
                "merged_at": now,
                "updated_at": now,
            }
        },
    )

    await collection.update_one(
        {"_id": edge_id, "user_id": user_id},
        {
            "$set": {
                "properties.status": "confirmed",
                "properties.reviewed_by": reviewed_by,
                "properties.reviewed_at": now,
                "properties.updated_at": now,
                "properties.winner_node_id": winner_id,
                "properties.loser_node_id": loser_id,
                "properties.applied_strategy": merge_strategy.value,
                "properties.edges_transferred": edges_transferred,
                "updated_at": now,
            }
        },
    )

    return ReviewResult(
        decision=ReviewDecision.CONFIRM,
        winner_node_id=winner_id,
        loser_node_id=loser_id,
        applied_strategy=merge_strategy,
        edges_transferred=edges_transferred,
        same_as_edge_id=edge_id,
    )


def _build_idempotent_confirm_result(
    *, edge_doc: dict[str, Any], edge_id: str
) -> ReviewResult:
    """Rebuild the result of an earlier confirm from the SAME_AS edge.

    The confirm writes these fields in the same update as the status, so a
    confirmed edge without them is corrupt.
    """

    props = edge_doc.get("properties") or {}
    audit_keys = (
        "winner_node_id",
        "loser_node_id",
        "applied_strategy",
        "edges_transferred",
    )
    missing = [key for key in audit_keys if props.get(key) is None]
    if missing:
        raise ValueError(
            f"SAME_AS pair {edge_id!r} is marked 'confirmed' but lacks audit "
            f"fields {missing}; database is in an inconsistent state."
        )

    return ReviewResult(
        decision=ReviewDecision.CONFIRM,
        winner_node_id=str(props["winner_node_id"]),
        loser_node_id=str(props["loser_node_id"]),
        applied_strategy=MergeStrategy(props["applied_strategy"]),
        edges_transferred=int(props["edges_transferred"]),
        same_as_edge_id=edge_id,
    )


def _decide_winner(
    a: dict[str, Any], b: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(winner, loser)``.

    The older node wins. Confidence and then ``_id`` break ties.
    """

    a_created = a.get("created_at")
    b_created = b.get("created_at")
    if a_created is not None and b_created is not None and a_created != b_created:
        return (a, b) if a_created < b_created else (b, a)

    a_conf = float(a.get("confidence") or 0.0)
    b_conf = float(b.get("confidence") or 0.0)
    if a_conf != b_conf:
        return (a, b) if a_conf > b_conf else (b, a)

    return (a, b) if str(a["_id"]) <= str(b["_id"]) else (b, a)


async def _transfer_edges(
    *,
    collection: Any,
    user_id: PydanticObjectId,
    loser_id: str,
    winner_id: str,
    audit_edge_id: str,
    now: datetime,
) -> int:
    """Move every edge of the loser to the winner and return the count.

    The ``_id`` of an edge contains its endpoints, so a move is an upsert
    under a new ``_id`` followed by a delete. When the winner already has the
    edge, the sources are combined and the winner's properties take priority.
    Edges that would link the winner to itself are dropped and counted.
    """

    transferred = 0

    cursor = collection.find(
        {
            "user_id": user_id,
            "kind": "edge",
            "_id": {"$ne": audit_edge_id},
            "$or": [
                {"source_node_id": loser_id},
                {"target_node_id": loser_id},
            ],
        }
    )

    async for edge in cursor:
        old_id = str(edge["_id"])
        old_src = str(edge.get("source_node_id") or "")
        old_tgt = str(edge.get("target_node_id") or "")
        edge_type_raw = edge.get("type")
        if edge_type_raw is None:
            await collection.delete_one({"_id": old_id, "user_id": user_id})
            continue

        new_src = winner_id if old_src == loser_id else old_src
        new_tgt = winner_id if old_tgt == loser_id else old_tgt

        if new_src == new_tgt:
            await collection.delete_one({"_id": old_id, "user_id": user_id})
            transferred += 1
            continue

        edge_type = EdgeType(edge_type_raw)
        new_id = build_edge_id(new_src, edge_type, new_tgt)

        if new_id == audit_edge_id:
            await collection.delete_one({"_id": old_id, "user_id": user_id})
            continue

        if new_id == old_id:
            continue

        loser_sources = list(edge.get("sources") or [])
        loser_properties = edge.get("properties") or {}

        await collection.update_one(
            {"_id": new_id, "user_id": user_id},
            [
                {
                    "$set": {
                        "user_id": user_id,
                        "kind": "edge",
                        "type": edge_type.value,
                        "source_node_id": new_src,
                        "source_type": {
                            "$ifNull": [
                                "$source_type",
                                edge.get("source_type"),
                            ]
                        },
                        "target_node_id": new_tgt,
                        "target_type": {
                            "$ifNull": [
                                "$target_type",
                                edge.get("target_type"),
                            ]
                        },
                        "sources": {
                            "$setUnion": [
                                {"$ifNull": ["$sources", []]},
                                loser_sources,
                            ]
                        },
                        "properties": {
                            "$mergeObjects": [
                                loser_properties,
                                {"$ifNull": ["$properties", {}]},
                            ]
                        },
                        "created_at": {
                            "$ifNull": [
                                "$created_at",
                                edge.get("created_at") or now,
                            ]
                        },
                        "updated_at": now,
                    }
                }
            ],
            upsert=True,
        )

        await collection.delete_one({"_id": old_id, "user_id": user_id})
        transferred += 1

    return transferred
