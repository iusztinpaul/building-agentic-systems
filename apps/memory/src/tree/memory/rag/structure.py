"""The rag **Memory structure**: the document, parent and child tree as rows."""

import logging
from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId
from pymongo import AsyncMongoClient

from tree.config.app_config import app_config
from tree.entities.memory import MEMORY_COLLECTION, EdgeType, build_edge_id
from tree.memory.rag.types import MemoryStructure, RetrievalResult

logger = logging.getLogger(__name__)

EMPTY_MEMORY_MESSAGE = (
    "Memory is empty for this user — run make memory-run-pipeline first."
)
NO_RESULTS_MESSAGE = 'No results for "{query}" — nothing to draw.'

UNDATED = datetime.min.replace(tzinfo=UTC)

NO_EMBEDDING = {"embedding": 0}


def as_utc(value: Any) -> datetime | None:
    """Parse an ISO string or a datetime, and read a naive value as UTC."""

    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def document_recency(row: dict[str, Any]) -> datetime:
    """Return the date of a document row. A row without a date ranks last."""

    return (
        as_utc((row.get("properties") or {}).get("date"))
        or as_utc(row.get("created_at"))
        or UNDATED
    )


def rank_by_provenance(
    row: dict[str, Any], provenance_rank: dict[PydanticObjectId, int]
) -> int | None:
    """Return the best (smallest) document rank among the row's ``sources``."""

    ranks = [
        provenance_rank[source]
        for source in row.get("sources") or []
        if source in provenance_rank
    ]
    return min(ranks, default=None)


def rank_recent_documents(
    rows: list[dict[str, Any]], max_docs: int
) -> list[dict[str, Any]]:
    """Return the ``max_docs`` newest document rows, newest first.

    The ranking runs in Python because ``properties.date`` is a string and
    ``created_at`` is a BSON date.
    """

    by_id = sorted(rows, key=lambda row: str(row["_id"]))
    return sorted(by_id, key=document_recency, reverse=True)[:max_docs]


def synthesize_part_of_edges(
    nodes: list[dict[str, Any]], user_id: PydanticObjectId
) -> list[dict[str, Any]]:
    """Build a ``part_of`` edge for each row whose parent is in ``nodes``.

    ``rag`` mode stores no edges, but the **Graph renderer** needs them to drag
    children with their parent. The ids match those that a ``graphrag`` run
    stores. A parent outside ``nodes`` gets no edge, because the renderer would
    draw an ``unknown`` node. ``doc_rank`` lets the ``Documents`` slider hide an
    edge with its row.
    """

    node_ids = {row["_id"] for row in nodes}
    edges: list[dict[str, Any]] = []
    for row in nodes:
        parent_id = row.get("parent_id")
        if parent_id is None or parent_id not in node_ids:
            continue
        edges.append(
            {
                "_id": build_edge_id(row["_id"], EdgeType.PART_OF, parent_id),
                "kind": "edge",
                "type": EdgeType.PART_OF.value,
                "source_node_id": row["_id"],
                "target_node_id": parent_id,
                "user_id": user_id,
                "sources": row.get("sources", []),
                "doc_rank": row.get("doc_rank"),
            }
        )
    return edges


async def fetch_rag_structure(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    *,
    max_docs: int | None = None,
) -> MemoryStructure:
    """Return the trees of the newest documents, for a view without a query.

    ``max_docs`` defaults to ``query.full_graph_max_docs``. ``doc_rank`` starts
    at 1 for the newest document. The reads leave out ``embedding``, because the
    view draws no vector and the vectors are large.
    """

    max_docs = (
        max_docs if max_docs is not None else app_config.query.full_graph_max_docs
    )
    collection = client[database][MEMORY_COLLECTION]

    documents = [
        row
        async for row in collection.find(
            {"user_id": user_id, "kind": "node", "type": "document"}, NO_EMBEDDING
        )
    ]
    if not documents:
        return MemoryStructure()
    kept = rank_recent_documents(documents, max_docs)

    nodes: dict[Any, dict[str, Any]] = {}
    provenance_rank: dict[PydanticObjectId, int] = {}
    for rank, row in enumerate(kept, start=1):
        nodes[row["_id"]] = {**row, "doc_rank": rank}
        if row.get("sources"):
            provenance_rank.setdefault(row["sources"][0], rank)

    async for row in collection.find(
        {"user_id": user_id, "kind": "node", "sources": {"$in": list(provenance_rank)}},
        NO_EMBEDDING,
    ):
        if row["_id"] not in nodes:
            nodes[row["_id"]] = {
                **row,
                "doc_rank": rank_by_provenance(row, provenance_rank),
            }

    rows = list(nodes.values())
    edges = synthesize_part_of_edges(rows, user_id)
    logger.info(
        "Memory structure (rag): embedded %d of %d documents (most recent first) "
        "→ %d nodes, %d edges",
        len(kept),
        len(documents),
        len(rows),
        len(edges),
    )
    return MemoryStructure(nodes=rows, edges=edges)


async def fetch_retrieval_structure(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    retrieval: RetrievalResult,
) -> MemoryStructure:
    """Return the retrieved parents, their documents and only the matched children.

    ``doc_rank`` follows the order of ``retrieval.parents``, so it ranks by
    relevance. The child read also filters on ``parent_id``, so that a child
    never hangs under a parent that the view does not draw.
    """

    if not retrieval.parents:
        return MemoryStructure()

    document_rank: dict[str, int] = {}
    for parent in retrieval.parents:
        document_rank.setdefault(parent.document.document_id, len(document_rank) + 1)
    parent_ids = [parent.parent_id for parent in retrieval.parents]
    matched_ids = [
        child.child_id
        for parent in retrieval.parents
        for child in parent.matched_children
    ]
    collection = client[database][MEMORY_COLLECTION]

    documents = [
        row
        async for row in collection.find(
            {
                "user_id": user_id,
                "kind": "node",
                "type": "document",
                "_id": {"$in": list(document_rank)},
            },
            NO_EMBEDDING,
        )
    ]
    documents.sort(key=lambda row: document_rank[row["_id"]])
    provenance_rank: dict[PydanticObjectId, int] = {}
    for row in documents:
        for source in row.get("sources") or []:
            provenance_rank.setdefault(source, document_rank[row["_id"]])

    parents = {
        row["_id"]: row
        async for row in collection.find(
            {"user_id": user_id, "kind": "node", "_id": {"$in": parent_ids}},
            NO_EMBEDDING,
        )
    }
    children = [
        row
        async for row in collection.find(
            {
                "user_id": user_id,
                "kind": "node",
                "type": "chunk",
                "subtype": "child",
                "parent_id": {"$in": parent_ids},
                "_id": {"$in": matched_ids},
            },
            NO_EMBEDDING,
        )
    ]

    rows = [{**row, "doc_rank": document_rank[row["_id"]]} for row in documents]
    rows.extend(
        {**row, "doc_rank": rank_by_provenance(row, provenance_rank)}
        for row in [parents[pid] for pid in parent_ids if pid in parents] + children
    )
    edges = synthesize_part_of_edges(rows, user_id)
    logger.info(
        "Memory structure (rag query): %d parents under %d documents → %d nodes, "
        "%d edges",
        len(parents),
        len(documents),
        len(rows),
        len(edges),
    )
    return MemoryStructure(nodes=rows, edges=edges)
