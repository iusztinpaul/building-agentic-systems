"""MongoDB reads and writes of the clustering rows."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from beanie import PydanticObjectId
from pydantic import BaseModel, Field
from pymongo import AsyncMongoClient, UpdateOne

from tree.config.app_config import app_config
from tree.entities.clusters import MEMORY_CLUSTERS_COLLECTION, build_cluster_id
from tree.entities.memory import (
    MEMORY_COLLECTION,
    STORED_VECTOR_QUERY,
    from_stored_vector,
)
from tree.memory.clustering.core import NOISE_LABEL
from tree.memory.clustering.types import (
    EmbeddingMap,
    MapPoint,
    MemoryClusterInfo,
    QueryMap,
)
from tree.memory.rag.structure import rank_recent_documents

logger = logging.getLogger(__name__)

_SNIPPET_CHARS = 160

_POINT_PROJECTION: dict[str, int] = {
    "_id": 1,
    "sources": 1,
    "cluster_id": 1,
    "viz": 1,
    "properties.title": 1,
    "properties.heading_path": 1,
    "properties.content": 1,
}

_LEGACY_CLUSTER_FIELDS: dict[str, str] = {
    "summary": "",
    "keywords": "",
    "sample_chunk_ids": "",
}

_CHILD_ROW_FILTER: dict[str, Any] = {
    "kind": "node",
    "type": "chunk",
    "subtype": "child",
}

_CHILD_FILTER: dict[str, Any] = {
    **_CHILD_ROW_FILTER,
    "embedding": STORED_VECTOR_QUERY,
}


def _embedded_children_filter(user_id: PydanticObjectId) -> dict[str, Any]:
    return {"user_id": user_id, **_CHILD_FILTER}


class ChildEmbeddingRow(BaseModel):
    chunk_id: str = Field(description="The child chunk row's ``_id``.")
    embedding: list[float] = Field(description="Its Voyage vector, non-empty.")


class ClusterWriteCounts(BaseModel):
    """The rows that ``write_clustering_run`` touched.

    ``clusters_written`` and ``chunks_updated`` include rows whose values did not
    change.
    """

    clusters_written: int = Field(description="Cluster rows upserted for this run.")
    chunks_updated: int = Field(
        description="Child chunk rows that matched and got cluster_id + viz."
    )
    clusters_deleted: int = Field(
        description="Previous runs' cluster rows removed for this user."
    )


async def load_child_embeddings(
    client: AsyncMongoClient, database: str, user_id: PydanticObjectId
) -> list[ChildEmbeddingRow]:
    """Load the user's embedded **Child chunks**, sorted by ``_id``.

    UMAP and HDBSCAN reproduce a result only for the same input order. A vector
    that is not stored as float32 raises a ``ValueError``.
    """

    collection = client[database][MEMORY_COLLECTION]
    cursor = collection.find(
        _embedded_children_filter(user_id),
        {"_id": 1, "embedding": 1},
    ).sort("_id", 1)

    rows = [_to_child_row(document) async for document in cursor]
    logger.info(
        "Loaded %d embedded child chunks for user_id=%s from %s",
        len(rows),
        user_id,
        MEMORY_COLLECTION,
    )
    return rows


def _to_child_row(document: dict[str, Any]) -> ChildEmbeddingRow:
    return ChildEmbeddingRow(
        chunk_id=str(document["_id"]),
        embedding=from_stored_vector(document.get("embedding")),
    )


async def write_clustering_run(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    *,
    run_id: str,
    chunk_ids: list[str],
    labels: list[int],
    coords: list[tuple[float, float]],
    clusters: list[MemoryClusterInfo],
    now: datetime,
    config_fingerprint: str | None = None,
) -> ClusterWriteCounts:
    """Replace the user's previous **Clustering run** with this one.

    ``chunk_ids``, ``labels`` and ``coords`` are aligned by position. Noise chunks
    are written too, because a chunk with coordinates from an older run would be
    drawn in the wrong place. A rerun with the same ``run_id`` writes the same
    values.
    """

    if not (len(chunk_ids) == len(labels) == len(coords)):
        raise ValueError(
            "chunk_ids, labels and coords must describe the same chunks: got "
            f"{len(chunk_ids)} chunk_ids, {len(labels)} labels, "
            f"{len(coords)} coords"
        )
    if now.tzinfo is None:
        raise ValueError(f"now must be timezone-aware (UTC); got {now!r}")

    db = client[database]
    clusters_collection = db[MEMORY_CLUSTERS_COLLECTION]
    memory_collection = db[MEMORY_COLLECTION]

    deleted = await clusters_collection.delete_many(
        {"user_id": user_id, "run_id": {"$ne": run_id}}
    )

    clusters_written = 0
    if clusters:
        result = await clusters_collection.bulk_write(
            [
                UpdateOne(
                    {"_id": build_cluster_id(user_id, cluster.cluster_id)},
                    {
                        "$set": _cluster_row(
                            user_id,
                            cluster,
                            run_id=run_id,
                            now=now,
                            config_fingerprint=config_fingerprint,
                        ),
                        "$unset": _LEGACY_CLUSTER_FIELDS,
                    },
                    upsert=True,
                )
                for cluster in clusters
            ],
            ordered=False,
        )
        clusters_written = result.upserted_count + result.matched_count

    chunks_updated = 0
    if chunk_ids:
        result = await memory_collection.bulk_write(
            [
                UpdateOne(
                    {"_id": chunk_id},
                    {
                        "$set": {
                            "cluster_id": int(label),
                            "viz": {"x": float(x), "y": float(y), "run_id": run_id},
                            "updated_at": now,
                        }
                    },
                )
                for chunk_id, label, (x, y) in zip(
                    chunk_ids, labels, coords, strict=True
                )
            ],
            ordered=False,
        )
        chunks_updated = result.matched_count

    counts = ClusterWriteCounts(
        clusters_written=clusters_written,
        chunks_updated=chunks_updated,
        clusters_deleted=deleted.deleted_count,
    )
    logger.info(
        "Clustering run %s for user_id=%s: wrote %d cluster rows, updated %d "
        "chunks, deleted %d stale cluster rows",
        run_id,
        user_id,
        counts.clusters_written,
        counts.chunks_updated,
        counts.clusters_deleted,
    )
    return counts


def _cluster_row(
    user_id: PydanticObjectId,
    cluster: MemoryClusterInfo,
    *,
    run_id: str,
    now: datetime,
    config_fingerprint: str | None,
) -> dict[str, Any]:
    """Build every field of the row, so that no value of an older run remains."""

    return {
        "user_id": user_id,
        "run_id": run_id,
        "cluster_id": cluster.cluster_id,
        "label": cluster.label,
        "size": cluster.size,
        "centroid": {"x": cluster.centroid_x, "y": cluster.centroid_y},
        "config_fingerprint": config_fingerprint,
        "created_at": now,
    }


async def latest_run_id(
    client: AsyncMongoClient, database: str, user_id: PydanticObjectId
) -> str | None:
    """Return the id of the user's latest **Clustering run**.

    A run that found only noise has no cluster rows, so its id is read from the
    chunks.
    """

    db = client[database]
    row = await db[MEMORY_CLUSTERS_COLLECTION].find_one(
        {"user_id": user_id}, {"run_id": 1}, sort=[("created_at", -1)]
    )
    if row is not None:
        return str(row["run_id"])

    child = await db[MEMORY_COLLECTION].find_one(
        {"user_id": user_id, **_CHILD_ROW_FILTER, "viz.run_id": {"$exists": True}},
        {"viz": 1},
    )
    if child is None:
        return None
    return str((child.get("viz") or {})["run_id"])


async def unchanged_run_id(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    *,
    config_fingerprint: str,
) -> str | None:
    """Return the latest run's id when a rerun would give the same result.

    A run is seeded, so the same chunks and the same config give the same clusters.
    The comparison of the cluster sizes detects deleted chunks. A run that found
    only noise has no cluster rows to compare, so it always runs again.
    """

    run_id = await latest_run_id(client, database, user_id)
    if run_id is None:
        return None
    db = client[database]
    rows = (
        await db[MEMORY_CLUSTERS_COLLECTION]
        .find(
            {"user_id": user_id, "run_id": run_id},
            {"size": 1, "config_fingerprint": 1},
        )
        .to_list()
    )
    if not rows or any(
        row.get("config_fingerprint") != config_fingerprint for row in rows
    ):
        return None
    collection = db[MEMORY_COLLECTION]
    children = _embedded_children_filter(user_id)
    total = await collection.count_documents(children)
    in_run = {**children, "viz.run_id": run_id}
    if await collection.count_documents(in_run) != total:
        return None
    clustered = await collection.count_documents({**in_run, "cluster_id": {"$gte": 0}})
    if clustered != sum(int(row.get("size") or 0) for row in rows):
        return None
    return run_id


async def load_embedding_map(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    *,
    max_docs: int | None = None,
    capped: bool = True,
) -> EmbeddingMap | None:
    """Read the **Embedding map** of the user's latest run.

    Only the points are limited to the ``max_docs`` most recent documents. The
    counts cover the whole run, or the chunks cut by the limit would count as
    unclustered. ``capped=False`` ignores ``max_docs``. The result is ``None`` when
    the user has no embedded chunk.
    """

    run_id = await latest_run_id(client, database, user_id)

    db = client[database]
    memory_collection = db[MEMORY_COLLECTION]
    kept, documents = await _recent_documents(
        memory_collection, user_id, max_docs, capped=capped
    )
    plotted: dict[str, Any] = {"sources": {"$in": _sources_of(kept)}} if capped else {}
    children = _embedded_children_filter(user_id)
    total_children = await memory_collection.count_documents(children)

    if total_children == 0:
        return None
    if run_id is None:
        return EmbeddingMap(
            run_id=None,
            clusters=[],
            points=[],
            total_children=total_children,
            unclustered=total_children,
            clustered=0,
            noise=0,
            plotted_documents=len(kept),
            total_documents=len(documents),
        )

    cluster_rows = (
        await db[MEMORY_CLUSTERS_COLLECTION]
        .find({"user_id": user_id, "run_id": run_id})
        .to_list()
    )
    clusters = sorted(
        (_to_cluster_info(row) for row in cluster_rows),
        key=lambda cluster: cluster.size,
        reverse=True,
    )

    point_cursor = memory_collection.find(
        {**children, "viz.run_id": run_id, **plotted}, _POINT_PROJECTION
    )
    points = [_to_map_point(document) async for document in point_cursor]

    clustered = await memory_collection.count_documents(
        {**children, "viz.run_id": run_id}
    )
    noise = await memory_collection.count_documents(
        {**children, "viz.run_id": run_id, "cluster_id": NOISE_LABEL}
    )
    logger.info(
        "Embedding map %s for user_id=%s: plotting %d of %d clustered chunks "
        "(the %d most-recent of %d documents)",
        run_id,
        user_id,
        len(points),
        clustered,
        len(kept),
        len(documents),
    )
    return EmbeddingMap(
        run_id=run_id,
        clusters=clusters,
        points=points,
        total_children=total_children,
        unclustered=total_children - clustered,
        clustered=clustered,
        noise=noise,
        plotted_documents=len(kept),
        total_documents=len(documents),
    )


async def load_query_map(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    chunk_ids: set[str],
    *,
    max_docs: int | None = None,
    capped: bool = True,
    with_reference: bool = True,
) -> QueryMap:
    """Read the chunks in ``chunk_ids`` and the other chunks around them.

    A match is drawn even when its document is not among the ``max_docs`` most
    recent ones. ``capped=False`` ignores ``max_docs``.
    """

    run_id = await latest_run_id(client, database, user_id)
    if run_id is None:
        return QueryMap(
            matched=[],
            reference=[],
            matched_without_2d=len(chunk_ids),
            plotted_documents=0,
            total_documents=0,
        )
    collection = client[database][MEMORY_COLLECTION]
    kept, documents = await _recent_documents(
        collection, user_id, max_docs, capped=capped
    )
    scope: dict[str, Any] = {"_id": {"$in": list(chunk_ids)}}
    if with_reference:
        scope = (
            {"$or": [{"sources": {"$in": _sources_of(kept)}}, scope]} if capped else {}
        )
    cursor = collection.find(
        {**_embedded_children_filter(user_id), "viz.run_id": run_id, **scope},
        _POINT_PROJECTION,
    ).sort("_id", 1)
    points = [_to_map_point(document) async for document in cursor]
    matched = [point for point in points if point.chunk_id in chunk_ids]
    return QueryMap(
        matched=matched,
        reference=[point for point in points if point.chunk_id not in chunk_ids],
        matched_without_2d=len(chunk_ids) - len(matched),
        plotted_documents=len(kept),
        total_documents=len(documents),
    )


async def _recent_documents(
    collection: Any,
    user_id: PydanticObjectId,
    max_docs: int | None,
    *,
    capped: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return the ``max_docs`` most recent document rows, and all document rows."""

    max_docs = (
        max_docs if max_docs is not None else app_config.query.full_graph_max_docs
    )
    documents = await collection.find(
        {"user_id": user_id, "kind": "node", "type": "document"},
        {"_id": 1, "sources": 1, "properties.date": 1, "created_at": 1},
    ).to_list()
    if not capped:
        return documents, documents
    return rank_recent_documents(documents, max_docs), documents


def _sources_of(documents: list[dict[str, Any]]) -> list[Any]:
    """Return the ids that the chunks of these documents carry in ``sources``."""

    return list({row["sources"][0] for row in documents if row.get("sources")})


def _to_cluster_info(row: dict[str, Any]) -> MemoryClusterInfo:
    centroid = row.get("centroid") or {}
    return MemoryClusterInfo(
        cluster_id=int(row["cluster_id"]),
        label=row.get("label") or "",
        size=int(row.get("size") or 0),
        centroid_x=float(centroid.get("x", 0.0)),
        centroid_y=float(centroid.get("y", 0.0)),
    )


def _to_map_point(document: dict[str, Any]) -> MapPoint:
    properties = document.get("properties") or {}
    viz = document.get("viz") or {}
    cluster_id = document.get("cluster_id")
    return MapPoint(
        chunk_id=str(document["_id"]),
        x=float(viz["x"]),
        y=float(viz["y"]),
        cluster_id=NOISE_LABEL if cluster_id is None else int(cluster_id),
        title=properties.get("title"),
        heading_path=list(properties.get("heading_path") or []),
        snippet=(properties.get("content") or "")[:_SNIPPET_CHARS],
    )
