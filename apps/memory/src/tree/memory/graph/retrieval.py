"""Graph retrieval.

Hybrid search finds the seed nodes and edge traversal expands them.
"""

import logging
from collections import Counter
from typing import Any

from beanie import PydanticObjectId
from pymongo import AsyncMongoClient

from tree.config.app_config import app_config
from tree.entities.memory import MEMORY_COLLECTION
from tree.memory.rag.retrieval import group_children_by_parent
from tree.memory.rag.search import hybrid_search
from tree.memory.rag.structure import (
    NO_EMBEDDING,
    rank_by_provenance,
    rank_recent_documents,
)
from tree.memory.rag.types import ScoredHit
from tree.memory.graph.types import QueryResult
from tree.models.base import BaseEmbeddingModel
from tree.observability import track

logger = logging.getLogger(__name__)

CLOSURE_ADDED = "_closure_added"


@track(name="expand_graph")
async def expand_graph(
    client: AsyncMongoClient,
    database: str,
    node_ids: list[Any],
    user_id: PydanticObjectId,
    *,
    max_hops: int | None = None,
) -> QueryResult:
    """Return the nodes and edges within ``max_hops`` of the seed ``node_ids``.

    One pass follows edges forwards and one follows them backwards.
    ``$graphLookup`` counts ``maxDepth`` from 0, so 0 is one hop.
    """

    max_hops = max_hops if max_hops is not None else app_config.query.max_hops
    db = client[database]
    collection = db[MEMORY_COLLECTION]

    if not node_ids or max_hops == 0:
        all_nodes: list[dict[str, Any]] = []
        if node_ids:
            async for node in collection.find(
                {
                    "user_id": user_id,
                    "kind": "node",
                    "_id": {"$in": list(node_ids)},
                }
            ):
                all_nodes.append(node)
        all_nodes, all_edges = await _attach_part_of_closure(
            collection, user_id, all_nodes, []
        )
        return QueryResult(nodes=all_nodes, edges=all_edges)

    depth = max_hops - 1

    pipeline = [
        {"$match": {"user_id": user_id, "kind": "node", "_id": {"$in": node_ids}}},
        {
            "$graphLookup": {
                "from": MEMORY_COLLECTION,
                "startWith": "$_id",
                "connectFromField": "target_node_id",
                "connectToField": "source_node_id",
                "as": "outgoing",
                "maxDepth": depth,
                "restrictSearchWithMatch": {"user_id": user_id, "kind": "edge"},
            }
        },
        {
            "$graphLookup": {
                "from": MEMORY_COLLECTION,
                "startWith": "$_id",
                "connectFromField": "source_node_id",
                "connectToField": "target_node_id",
                "as": "incoming",
                "maxDepth": depth,
                "restrictSearchWithMatch": {"user_id": user_id, "kind": "edge"},
            }
        },
        {"$project": {"edges": {"$setUnion": ["$outgoing", "$incoming"]}}},
    ]

    cursor = await collection.aggregate(pipeline)

    seen_edge_ids: set = set()
    all_edges: list[dict[str, Any]] = []
    node_id_set: set[Any] = set(node_ids)

    async for doc in cursor:
        for edge in doc.get("edges", []):
            edge_key = edge["_id"]
            if edge_key in seen_edge_ids:
                continue
            seen_edge_ids.add(edge_key)
            all_edges.append(edge)
            node_id_set.add(edge["source_node_id"])
            node_id_set.add(edge["target_node_id"])

    all_nodes: list[dict[str, Any]] = []
    if node_id_set:
        async for node in collection.find(
            {
                "user_id": user_id,
                "kind": "node",
                "_id": {"$in": list(node_id_set)},
            }
        ):
            all_nodes.append(node)

    all_nodes, all_edges = await _attach_part_of_closure(
        collection, user_id, all_nodes, all_edges
    )

    logger.info(
        "Graph expansion: %d seed(s) → %d nodes, %d edges (%d hops)",
        len(node_ids),
        len(all_nodes),
        len(all_edges),
        max_hops,
    )

    return QueryResult(nodes=all_nodes, edges=all_edges)


async def _attach_part_of_closure(
    collection: Any,
    user_id: PydanticObjectId,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Complete the ``part_of`` chain from every chunk up to its document.

    A chunk found on the last hop arrives without its ``part_of`` edge. The
    first read also fetches the edges of parents that are not in the result
    yet, so two reads complete the chain from child to parent to document.

    Added rows are marked ``CLOSURE_ADDED`` and appended at the end. A parent
    with no child in the result gets a ``child_count`` instead of its children.
    """

    chunks = [row for row in nodes if row.get("type") == "chunk"]
    if not chunks:
        return nodes, edges

    node_ids = {row["_id"] for row in nodes}
    lookahead = {
        row["parent_id"]
        for row in chunks
        if row.get("subtype") == "child" and row.get("parent_id") is not None
    } - node_ids
    up_sources = {row["_id"] for row in chunks} | lookahead
    parent_ids = {
        row["_id"] for row in chunks if row.get("subtype") == "parent"
    } | lookahead
    walked = [
        edge
        async for edge in collection.find(
            {
                "user_id": user_id,
                "kind": "edge",
                "type": "part_of",
                "$or": [
                    {"source_node_id": {"$in": list(up_sources)}},
                    {"target_node_id": {"$in": list(parent_ids)}},
                ],
            }
        )
    ]
    up = [edge for edge in walked if edge["source_node_id"] in up_sources]

    missing = {edge["target_node_id"] for edge in up} - node_ids
    hydrated = [
        {**row, CLOSURE_ADDED: True}
        async for row in collection.find(
            {"user_id": user_id, "kind": "node", "_id": {"$in": list(missing)}}
        )
    ]
    node_ids |= {row["_id"] for row in hydrated}
    edge_ids = {edge["_id"] for edge in edges}
    added = [
        {**edge, CLOSURE_ADDED: True}
        for edge in up
        if edge["_id"] not in edge_ids
        and edge["source_node_id"] in node_ids
        and edge["target_node_id"] in node_ids
    ]

    children = Counter(
        edge["target_node_id"]
        for edge in walked
        if edge["target_node_id"] in parent_ids
    )
    all_nodes = [*nodes, *hydrated]
    drawn = {row.get("parent_id") for row in all_nodes if row.get("subtype") == "child"}
    stamped = 0
    for i, row in enumerate(all_nodes):
        count = children[row["_id"]]
        if row.get("subtype") == "parent" and count and row["_id"] not in drawn:
            all_nodes[i] = {**row, "child_count": count}
            stamped += 1

    logger.debug(
        "part_of closure: +%d node(s), +%d edge(s), %d parent(s) with hidden children",
        len(hydrated),
        len(added),
        stamped,
    )
    return all_nodes, [*edges, *added]


def ranked_rows(result: QueryResult) -> list[dict[str, Any]]:
    """Return the rows in the order the model reads them.

    Rows that the ``part_of`` closure added come last, so a cut at
    ``max_results`` drops them first. The ``CLOSURE_ADDED`` marker is removed.
    """

    rows = sorted(
        [*result.nodes, *result.edges], key=lambda row: bool(row.get(CLOSURE_ADDED))
    )
    return [{k: v for k, v in row.items() if k != CLOSURE_ADDED} for row in rows]


@track(name="query_memory")
async def query_memory(
    client: AsyncMongoClient,
    database: str,
    query: str,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId,
    *,
    top_k: int | None = None,
    max_hops: int | None = None,
) -> QueryResult:
    """Search for seed nodes and expand the graph around them.

    ``node_filter={}`` lets entities and documents be seeds next to the
    **Child chunk** rows. The nodes carry ``doc_rank`` for the **Graph
    renderer**, and the serializers for the model remove it.
    """

    top_k = top_k if top_k is not None else app_config.query.top_k
    collection = client[database][MEMORY_COLLECTION]

    hits = (
        await hybrid_search(
            collection, query, embedding_model, user_id, limit=top_k, node_filter={}
        )
    ).hits
    if not hits:
        logger.info("No seed nodes found for query: %s", query[:100])
        return QueryResult()

    seed_ids = _seed_ids(hits)

    result = await expand_graph(client, database, seed_ids, user_id, max_hops=max_hops)
    return _rank_by_relevance(result, hits)


def _seed_ids(hits: list[ScoredHit]) -> list[Any]:
    """Return the ids to expand from, with each child replaced by its parent.

    The **Parent chunk** is the retrieval unit. Expanding from the child too
    would add ``part_of`` edges but no information.
    """

    children: list[ScoredHit] = []
    other_ids: list[Any] = []
    for hit in hits:
        if hit.doc.get("type") == "chunk" and hit.doc.get("subtype") == "child":
            children.append(hit)
        else:
            other_ids.append(hit.doc["_id"])

    seed_ids = list(group_children_by_parent(children))
    seed_ids.extend(node_id for node_id in other_ids if node_id not in seed_ids)
    return seed_ids


def _rank_by_relevance(result: QueryResult, hits: list[ScoredHit]) -> QueryResult:
    """Stamp ``doc_rank`` on the nodes by search relevance.

    A document ranks by its best hit, and a hit belongs to a document when
    their ``sources`` overlap. Documents without a hit come last. Any other
    node takes the best rank among its ``sources``. A node without a ranked
    source stays unstamped and is always shown. The scores come from ``hits``
    because the expanded rows have none.
    """

    documents = [row for row in result.nodes if row.get("type") == "document"]
    if not hits or not documents:
        return result

    best: dict[Any, float] = {}
    for row in documents:
        provenance = set(row.get("sources") or [])
        scores = [
            hit.score for hit in hits if provenance & set(hit.doc.get("sources") or [])
        ]
        if scores:
            best[row["_id"]] = max(scores)
    ranked = sorted(
        documents,
        key=lambda row: (
            row["_id"] not in best,
            -best.get(row["_id"], 0.0),
            str(row["_id"]),
        ),
    )

    document_rank: dict[Any, int] = {}
    provenance_rank: dict[PydanticObjectId, int] = {}
    for rank, row in enumerate(ranked, start=1):
        document_rank[row["_id"]] = rank
        for source in row.get("sources") or []:
            provenance_rank.setdefault(source, rank)

    nodes: list[dict[str, Any]] = []
    for row in result.nodes:
        rank = document_rank.get(row["_id"]) or rank_by_provenance(row, provenance_rank)
        nodes.append(row if rank is None else {**row, "doc_rank": rank})
    logger.debug(
        "Relevance rank: %d document(s), %d of %d node rows ranked",
        len(ranked),
        sum("doc_rank" in row for row in nodes),
        len(nodes),
    )
    return QueryResult(nodes=nodes, edges=result.edges)


async def fetch_full_graph(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    *,
    max_docs: int | None = None,
) -> QueryResult:
    """Load the **Full graph** of the ``max_docs`` most recent documents.

    Each row carries the ``doc_rank`` of its most recent kept document. The
    **Graph renderer**'s ``Documents`` slider reveals rows by it.

    A node that only excluded documents own is left out, and so are its edges.
    An endpoint that no document owns is kept when a kept document's edge
    reaches it. An edge without ``sources``, such as a manual ``same_as``, is
    kept only when both endpoints are in the graph.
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
    kept = rank_recent_documents(documents, max_docs)

    nodes: dict[Any, dict[str, Any]] = {}
    provenance_rank: dict[PydanticObjectId, int] = {}
    for rank, row in enumerate(kept, start=1):
        nodes[row["_id"]] = {**row, "doc_rank": rank}
        if not row.get("sources"):
            logger.debug("Document %s has no sources: embedded alone", row["_id"])
            continue
        provenance_rank.setdefault(row["sources"][0], rank)
    provenance = list(provenance_rank)

    async for row in collection.find(
        {"user_id": user_id, "kind": "node", "sources": {"$in": provenance}},
        NO_EMBEDDING,
    ):
        if row["_id"] not in nodes:
            rank = rank_by_provenance(row, provenance_rank)
            nodes[row["_id"]] = {**row, "doc_rank": rank}

    edges = [
        {**row, "doc_rank": rank_by_provenance(row, provenance_rank)}
        async for row in collection.find(
            {
                "user_id": user_id,
                "kind": "edge",
                "$or": [{"sources": {"$in": provenance}}, {"sources": []}],
            }
        )
    ]

    endpoint_rank: dict[Any, int] = {}
    for edge in edges:
        if edge["doc_rank"] is None:
            continue
        for endpoint in (edge.get("source_node_id"), edge.get("target_node_id")):
            if endpoint not in nodes:
                endpoint_rank[endpoint] = min(
                    endpoint_rank.get(endpoint, edge["doc_rank"]), edge["doc_rank"]
                )
    async for row in collection.find(
        {"user_id": user_id, "kind": "node", "_id": {"$in": list(endpoint_rank)}},
        NO_EMBEDDING,
    ):
        if row.get("sources") and rank_by_provenance(row, provenance_rank) is None:
            continue
        nodes[row["_id"]] = {**row, "doc_rank": endpoint_rank[row["_id"]]}

    included: list[dict[str, Any]] = []
    for edge in edges:
        source, target = edge.get("source_node_id"), edge.get("target_node_id")
        if source not in nodes or target not in nodes:
            continue
        if edge["doc_rank"] is None:
            edge["doc_rank"] = min(nodes[source]["doc_rank"], nodes[target]["doc_rank"])
        included.append(edge)
    edges = included
    logger.info(
        "Full graph: embedded %d of %d documents (most recent first) → %d nodes, %d edges",
        len(kept),
        len(documents),
        len(nodes),
        len(edges),
    )
    return QueryResult(nodes=list(nodes.values()), edges=edges)
