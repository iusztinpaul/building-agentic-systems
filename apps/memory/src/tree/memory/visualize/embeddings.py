"""Payload builders for the **Embedding map**, drawn by the template in ``visualize/graph.py``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tree.memory.clustering.types import EmbeddingMap, MapPoint, QueryMap
from tree.memory.visualize.graph import _DEFAULT_DISPLAY, _render_graph_file

CLUSTER_PALETTE: tuple[str, ...] = (
    "#1f77b4",
    "#aec7e8",
    "#ff7f0e",
    "#ffbb78",
    "#2ca02c",
    "#98df8a",
    "#d62728",
    "#ff9896",
    "#9467bd",
    "#c5b0d5",
    "#8c564b",
    "#c49c94",
    "#e377c2",
    "#f7b6d2",
    "#bcbd22",
    "#dbdb8d",
    "#17becf",
    "#9edae5",
    "#393b79",
    "#e7ba52",
)

NOISE_COLOUR = "#9e9e9e"

UNCLUSTERED_COLOUR = "#d5d8de"

NO_EMBEDDINGS_MESSAGE = (
    "No embedded chunks for this user yet — nothing to map. Ingest documents "
    "first (make memory-run-pipeline)."
)

MATCHED_COLOUR = "#1f77b4"

_MATCHED_LABEL = "matched chunks"
_REFERENCE_LABEL = "other chunks"
_REFERENCE_ID = -2

REFERENCE_COLOUR = "#bcc1c9"

_REFERENCE_NODE_SIZE = 3

_MAP_NODE_SIZE = 4

_UNTITLED = "(untitled)"


def cluster_colour(cluster_id: int) -> str:
    if cluster_id < 0:
        return NOISE_COLOUR
    return CLUSTER_PALETTE[cluster_id % len(CLUSTER_PALETTE)]


def missing_2d_warning(missing: int, total: int) -> str | None:
    """Return the warning about chunks without map coordinates, if there are any.

    Only a **Clustering run** computes coordinates, so a chunk ingested after
    the latest run cannot be drawn.
    """

    if missing <= 0:
        return None
    return (
        f"{missing}/{total} chunks don’t have a 2D embedding. Run the clustering "
        "algorithm manually or wait for the scheduled offline pipeline to "
        "compute them."
    )


def unclustered_warning(embedding_map: EmbeddingMap) -> str | None:
    return missing_2d_warning(embedding_map.unclustered, embedding_map.total_children)


def to_embedding_map_payload(
    embedding_map: EmbeddingMap, *, hulls: bool = False
) -> dict[str, Any]:
    """Build the payload for the map of the whole memory.

    The ``summary`` counts the drawn points, which come from the most recent
    documents only. The legend and the warning count the whole
    **Clustering run**. The two counts differ on purpose.

    A partly written run can stamp points with a cluster that has no legend
    row. Those nodes carry their own colour.

    Args:
        hulls: Initial state of the "Cluster hulls" toggle.
    """

    labels = {cluster.cluster_id: cluster.label for cluster in embedding_map.clusters}

    nodes: list[dict[str, Any]] = []
    for point in embedding_map.points:
        node = _map_node(point, cluster=_cluster_label(labels, point.cluster_id))
        if point.cluster_id >= 0 and point.cluster_id not in labels:
            node["color"] = cluster_colour(point.cluster_id)
        nodes.append(node)

    legend = _legend_rows(embedding_map)

    return {
        "nodes": nodes,
        "edges": [],
        "layout": "fixed",
        "controls": {"display": dict(_DEFAULT_DISPLAY)},
        "hulls": hulls,
        "legend": legend,
        "warning": unclustered_warning(embedding_map),
        "summary": (
            f"Embedding map: {len(embedding_map.points)} of "
            f"{embedding_map.clustered} chunks ("
            f"{_documents_clause(embedding_map.plotted_documents, embedding_map.total_documents)}"
            f") in {len(embedding_map.clusters)} clusters "
            f"(+{embedding_map.noise} noise)"
        ),
    }


def to_query_map_payload(query_map: QueryMap, query: str) -> dict[str, Any]:
    """Build the payload for a query, with the matches in colour over a grey cloud.

    The grey nodes go first. Sigma draws in insertion order, so the cloud never
    hides a match. The nodes drop the cluster ids of the run, because the
    template would paint an id without a legend row grey.

    The grey is opaque. Sigma expects premultiplied colours, so a translucent
    grey renders white on the white canvas.
    """

    nodes = [
        {**_map_node(point), "cluster_id": _REFERENCE_ID, "size": _REFERENCE_NODE_SIZE}
        for point in query_map.reference
    ]
    nodes += [{**_map_node(point), "cluster_id": -1} for point in query_map.matched]
    legend = [
        {
            "label": _MATCHED_LABEL,
            "size": len(query_map.matched),
            "color": MATCHED_COLOUR,
            "cluster_id": -1,
        }
    ]
    context = "matched chunks (the clustering run's UMAP layout, no cluster colours)"
    if query_map.reference:
        legend.append(
            {
                "label": _REFERENCE_LABEL,
                "size": len(query_map.reference),
                "color": REFERENCE_COLOUR,
                "cluster_id": _REFERENCE_ID,
            }
        )
        context = (
            f"matched chunks over {len(query_map.reference)} other chunks in grey "
            f"({_documents_clause(query_map.plotted_documents, query_map.total_documents)}"
            "; the clustering run's UMAP layout, no cluster colours)"
        )
    return {
        "nodes": nodes,
        "edges": [],
        "layout": "fixed",
        "controls": {"display": dict(_DEFAULT_DISPLAY)},
        "hulls": None,
        "legend": legend,
        "warning": missing_2d_warning(
            query_map.matched_without_2d,
            len(query_map.matched) + query_map.matched_without_2d,
        ),
        "summary": f"Embedding map for {query!r}: {len(query_map.matched)} {context}",
    }


def _documents_clause(plotted: int, total: int) -> str:
    if plotted >= total:
        return f"all {total} documents"
    return f"the {plotted} most-recent of {total} documents"


def _map_node(point: MapPoint, *, cluster: str | None = None) -> dict[str, Any]:
    """Build one map node with as few keys as possible.

    A map can hold 17k points, so every key adds to the page size. The template
    takes the colour from the legend row with the same ``cluster_id`` and the
    document title from ``name``. A node has no ``label``, because hundreds of
    chunk titles would overlap. Three decimals are finer than one pixel.
    """

    meta: dict[str, Any] = {} if cluster is None else {"cluster": cluster}
    if point.heading_path:
        meta["heading_path"] = " > ".join(point.heading_path)
    if point.snippet:
        meta["snippet"] = point.snippet
    return {
        "id": point.chunk_id,
        "type": "chunk",
        "name": point.title or _UNTITLED,
        "x": round(point.x, 3),
        "y": round(point.y, 3),
        "cluster_id": point.cluster_id,
        "size": _MAP_NODE_SIZE,
        "meta": meta,
    }


def _cluster_label(labels: dict[int, str], cluster_id: int) -> str:
    """Return the tooltip name of a cluster, whose row a partly written run can lack."""

    if cluster_id < 0:
        return "noise"
    return labels.get(cluster_id) or f"Cluster {cluster_id}"


def _legend_rows(embedding_map: EmbeddingMap) -> list[dict[str, Any]]:
    """Build the legend rows, with counts that cover the whole **Clustering run**.

    An empty grey row is left out, because a reader would look for it on the
    map. The template colours a point by the ``cluster_id`` of its row. The row
    for chunks without a 2D embedding has no points and no ``cluster_id``.
    """

    rows: list[dict[str, Any]] = [
        {
            "label": cluster.label,
            "size": cluster.size,
            "color": cluster_colour(cluster.cluster_id),
            "cluster_id": cluster.cluster_id,
        }
        for cluster in sorted(
            embedding_map.clusters, key=lambda cluster: cluster.size, reverse=True
        )
    ]
    if embedding_map.noise > 0:
        rows.append(
            {
                "label": "noise",
                "size": embedding_map.noise,
                "color": NOISE_COLOUR,
                "cluster_id": -1,
            }
        )
    if embedding_map.unclustered > 0:
        rows.append(
            {
                "label": "no 2D embedding (not shown)",
                "size": embedding_map.unclustered,
                "color": UNCLUSTERED_COLOUR,
            }
        )
    return rows


def render_embedding_map_file(
    payload: dict[str, Any], output: str | Path | None = None
) -> Path:
    """Write the map to ``output``.

    The default is ``.tree/graphs/embedding-map-<UTC-stamp>.html``.
    """

    return _render_graph_file(
        payload, query="embedding-map", output=Path(output) if output else None
    )
