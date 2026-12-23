"""**Parent-document retrieval**, which searches children and returns their parents.

Children are grouped in Python because the rank fusion also runs there. A
server-side ``$group`` would need the fused scores back inside MongoDB.
"""

from __future__ import annotations

import logging
from typing import Any

from beanie import PydanticObjectId
from pymongo import AsyncMongoClient

from tree.config.app_config import app_config
from tree.entities.memory import MEMORY_COLLECTION
from tree.memory.rag.search import hybrid_search
from tree.memory.rag.types import (
    DocumentMeta,
    MatchedChild,
    RetrievalOutcome,
    RetrievalResult,
    RetrievedParent,
    ScoredHit,
)
from tree.models.base import BaseEmbeddingModel
from tree.observability import track

logger = logging.getLogger(__name__)

_CHILD_HITS_PER_PARENT = 4

_CHILD_NODE_FILTER: dict[str, Any] = {"type": "chunk", "subtype": "child"}


@track(name="retrieve_parents")
async def retrieve_parents(
    client: AsyncMongoClient,
    database: str,
    query: str,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId,
    *,
    top_k: int | None = None,
) -> RetrievalResult:
    """Search the children and return their distinct parents, best first.

    Several hits often share a parent, so the search asks for
    ``_CHILD_HITS_PER_PARENT`` child hits per requested parent. Every read
    filters on ``user_id``, so that another tenant's row is never attached to a
    hit. ``top_k <= 0`` returns early, because a limit of 0 makes both search
    legs raise and reads as an outage in the logs.

    :class:`~tree.memory.rag.search.SearchUnavailableError` propagates, so that a
    caller does not read it as "nothing found".
    """

    top_k = top_k if top_k is not None else app_config.query.top_k
    if top_k <= 0:
        logger.info(
            "Skipping retrieval: top_k=%d asks for no parents (must be >= 1)", top_k
        )
        return RetrievalResult()

    collection = client[database][MEMORY_COLLECTION]

    result = await hybrid_search(
        collection,
        query,
        embedding_model,
        user_id,
        limit=top_k * _CHILD_HITS_PER_PARENT,
        node_filter=_CHILD_NODE_FILTER,
    )
    hits = result.hits
    outcome: RetrievalOutcome = "found" if hits else "nothing_found"
    grouped = group_children_by_parent(hits)
    if not grouped:
        logger.info(
            "No child hits for query (outcome=%s, search_mode=%s): %s",
            outcome,
            result.search_mode,
            query[:100],
        )
        return RetrievalResult(outcome=outcome, search_mode=result.search_mode)

    parent_rows = await _fetch_nodes(collection, user_id, list(grouped))
    document_ids = [
        row["parent_id"] for row in parent_rows.values() if row.get("parent_id")
    ]
    document_rows = await _fetch_nodes(collection, user_id, document_ids)

    parents: list[RetrievedParent] = []
    for parent_id, children in grouped.items():
        row = parent_rows.get(parent_id)
        if row is None:
            logger.warning(
                "Dropping %d child hit(s) %s: parent row %s is missing",
                len(children),
                [child.child_id for child in children],
                parent_id,
            )
            continue
        properties = row.get("properties") or {}
        parents.append(
            RetrievedParent(
                parent_id=str(parent_id),
                chunk_index=row.get("chunk_index"),
                heading_path=properties.get("heading_path") or [],
                content=properties.get("content") or "",
                score=children[0].score,
                document=_document_meta(row, document_rows),
                matched_children=children,
            )
        )

    logger.info(
        "Parent-document retrieval: %d child hit(s) -> %d parent(s), returning %d",
        len(hits),
        len(parents),
        min(len(parents), top_k),
    )
    return RetrievalResult(
        parents=parents[:top_k], outcome=outcome, search_mode=result.search_mode
    )


def group_children_by_parent(hits: list[ScoredHit]) -> dict[Any, list[MatchedChild]]:
    """Group child hits by parent, with the best parent and the best child first.

    Ties break on the id. Fusion often gives equal scores, and the answer would
    otherwise change order between identical calls.
    """

    grouped: dict[Any, list[MatchedChild]] = {}
    for hit in hits:
        parent_id = hit.doc.get("parent_id")
        if not parent_id:
            logger.warning(
                "Dropping child hit %s: the row carries no parent_id",
                hit.doc.get("_id"),
            )
            continue
        grouped.setdefault(parent_id, []).append(_matched_child(hit))

    for children in grouped.values():
        children.sort(key=lambda child: (-child.score, child.child_id))

    return dict(
        sorted(grouped.items(), key=lambda item: (-item[1][0].score, str(item[0])))
    )


def _matched_child(hit: ScoredHit) -> MatchedChild:
    properties = hit.doc.get("properties") or {}
    return MatchedChild(
        child_id=str(hit.doc["_id"]),
        chunk_index=hit.doc.get("chunk_index"),
        content=properties.get("content") or "",
        score=hit.score,
    )


async def _fetch_nodes(
    collection: Any, user_id: PydanticObjectId, node_ids: list[Any]
) -> dict[Any, dict[str, Any]]:
    if not node_ids:
        return {}
    rows: dict[Any, dict[str, Any]] = {}
    async for row in collection.find(
        {"user_id": user_id, "kind": "node", "_id": {"$in": list(set(node_ids))}}
    ):
        rows[row["_id"]] = row
    return rows


def _document_meta(
    parent_row: dict[str, Any], document_rows: dict[Any, dict[str, Any]]
) -> DocumentMeta:
    """Build the metadata from the ``document`` row.

    When that row is gone, the copy on the parent row is used, so that a valid
    hit is not lost.
    """

    document_id = parent_row.get("parent_id")
    row = document_rows.get(document_id)
    if row is None:
        logger.warning(
            "Document row %s missing for parent %s; falling back to the "
            "denormalised chunk metadata",
            document_id,
            parent_row.get("_id"),
        )
        row = parent_row
    properties = row.get("properties") or {}
    return DocumentMeta(
        document_id=str(document_id) if document_id else "",
        title=properties.get("title"),
        source_type=properties.get("source_type"),
        source_uri=properties.get("source_uri"),
        date=properties.get("date"),
    )
