"""The clustering recipe, from embeddings to labels and 2-D coordinates.

``umap`` and ``sklearn`` are imported inside the functions that use them. The
import takes about 3 s, and about 40 s on a new machine where numba compiles
umap's kernels.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import numpy as np

from tree.config.app_config import ClusteringConfig
from tree.memory.clustering.types import ClusteringResult

logger = logging.getLogger(__name__)

NOISE_LABEL = -1

_DEGENERATE_LABELS = (-2, -3)

_DISPLAY_COMPONENTS = 2


def reduce_and_cluster(
    embeddings: np.ndarray, config: ClusteringConfig
) -> ClusteringResult:
    """Label each embedding with a cluster and place it on the 2-D map.

    HDBSCAN finds almost no clusters in the raw high-dimensional space, so UMAP
    reduces the embeddings first. The 2-D map is a second UMAP fit on the raw
    embeddings, because projecting the reduced ones again would add distortion.
    HDBSCAN never runs on the 2-D points, because two dimensions do not preserve
    the neighbourhoods.

    The labels and coordinates follow the order of the input rows. The size check
    comes first, so a small corpus fails without the slow imports.

    scikit-learn also labels a row ``-2`` for infinite values and ``-3`` for NaN.
    Both become noise, as such a row could not be placed either.
    """

    row_count = len(embeddings)
    minimum = config.hdbscan.min_cluster_size
    if row_count < minimum:
        raise ValueError(
            f"Nothing to cluster: {row_count} embeddings < min_cluster_size "
            f"{minimum}. Embed more child chunks, or lower "
            "memory.clustering.hdbscan.min_cluster_size "
            "(TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE)."
        )

    logger.info(
        "Clustering %d embeddings (umap %d-d -> hdbscan min_cluster_size %d)",
        row_count,
        config.umap.n_components,
        minimum,
    )

    intermediate = _umap_reduce(
        embeddings, n_components=config.umap.n_components, config=config
    )
    raw_labels = _hdbscan_labels(intermediate, config)
    coords = _umap_reduce(embeddings, n_components=_DISPLAY_COMPONENTS, config=config)

    labels = [
        NOISE_LABEL if int(label) in _DEGENERATE_LABELS else int(label)
        for label in raw_labels
    ]
    _reject_non_finite(coords)

    logger.info(
        "Clustered %d embeddings into %d clusters (%d noise)",
        row_count,
        len(cluster_sizes(labels)),
        noise_count(labels),
    )
    return ClusteringResult(
        labels=labels,
        coords=[(float(x), float(y)) for x, y in coords],
    )


def _reject_non_finite(coords: np.ndarray) -> None:
    """Raise on NaN or infinite coordinates.

    ``json.dumps`` writes a bare ``NaN``, which ``JSON.parse`` in the browser
    rejects, so the map would stay blank.
    """

    finite = np.isfinite(coords)
    if not finite.all():
        offending = int(np.count_nonzero(~finite.all(axis=1)))
        raise ValueError(
            f"The 2-D UMAP fit produced non-finite coordinates for {offending} "
            "of the embeddings; they cannot be drawn or stored. Check the input "
            "embeddings for NaN/inf values."
        )


def _umap_reduce(
    embeddings: np.ndarray, *, n_components: int, config: ClusteringConfig
) -> np.ndarray:
    """Project ``embeddings`` to ``n_components`` dimensions.

    umap-learn caps ``n_neighbors`` at ``n - 1`` and forces ``n_jobs=1`` when
    ``random_state`` is set. Both are set here to avoid its warnings.
    """

    import umap  # noqa: PLC0415

    n_neighbors = min(config.umap.n_neighbors, len(embeddings) - 1)
    reducer = umap.UMAP(
        n_neighbors=n_neighbors,
        n_components=n_components,
        min_dist=config.umap.min_dist,
        metric=config.umap.metric,
        random_state=config.umap.random_state,
        n_jobs=1,
    )
    return np.asarray(reducer.fit_transform(embeddings), dtype=float)


def _hdbscan_labels(reduced: np.ndarray, config: ClusteringConfig) -> np.ndarray:
    """Cluster the rows of a UMAP projection.

    The metric is always euclidean, because a UMAP projection is euclidean whatever
    metric it was fitted with. ``copy=True`` avoids a warning in scikit-learn 1.9
    about the changing default.
    """

    from sklearn.cluster import HDBSCAN  # noqa: PLC0415

    clusterer = HDBSCAN(
        min_cluster_size=config.hdbscan.min_cluster_size,
        min_samples=config.hdbscan.min_samples,
        metric="euclidean",
        copy=True,
    )
    return clusterer.fit(reduced).labels_


def cluster_centroids_2d(
    coords: Sequence[tuple[float, float]] | np.ndarray,
    labels: Sequence[int] | np.ndarray,
) -> dict[int, tuple[float, float]]:
    """Return the mean map point of each cluster.

    Noise is excluded, because the mean of unrelated chunks has no meaning.
    """

    points = np.asarray(coords, dtype=float)
    label_array = np.asarray(labels)
    return {
        label: (
            float(points[label_array == label, 0].mean()),
            float(points[label_array == label, 1].mean()),
        )
        for label in _cluster_labels(label_array)
    }


def cluster_sizes(labels: Sequence[int] | np.ndarray) -> dict[int, int]:
    """Count the members of each cluster, without the noise."""

    label_array = np.asarray(labels)
    return {
        label: int(np.count_nonzero(label_array == label))
        for label in _cluster_labels(label_array)
    }


def noise_count(labels: Sequence[int] | np.ndarray) -> int:
    return int(np.count_nonzero(np.asarray(labels) == NOISE_LABEL))


def _cluster_labels(label_array: np.ndarray) -> list[int]:
    return sorted({int(label) for label in label_array} - {NOISE_LABEL})
