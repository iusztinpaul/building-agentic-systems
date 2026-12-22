"""The clustering recipe: UMAP, then HDBSCAN, then a separate 2-D UMAP.

Fakes stand in for the two libraries wherever the claim is about our own steps;
one slow class runs the real stack on Gaussian blobs.
"""

import sys
from types import ModuleType
from typing import Any

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.config.app_config import ClusteringConfig, HdbscanConfig, UmapConfig
from tree.memory.clustering import core
from tree.memory.clustering.core import (
    NOISE_LABEL,
    cluster_centroids_2d,
    cluster_sizes,
    noise_count,
    reduce_and_cluster,
)


def _config(*, min_cluster_size: int = 15) -> ClusteringConfig:
    return ClusteringConfig(
        umap=UmapConfig(
            n_neighbors=15,
            min_dist=0.0,
            metric="cosine",
            n_components=5,
            random_state=42,
        ),
        hdbscan=HdbscanConfig(min_cluster_size=min_cluster_size, min_samples=None),
    )


class _FakeReducer:
    """Stands in for ``_umap_reduce``: keeps the first ``n_components`` columns."""

    def __init__(self) -> None:
        self.calls: list[tuple[np.ndarray, int]] = []

    def __call__(
        self, embeddings: np.ndarray, *, n_components: int, config: ClusteringConfig
    ) -> np.ndarray:
        self.calls.append((np.array(embeddings), n_components))
        return np.asarray(embeddings)[:, :n_components]


class _FakeClusterer:
    """Stands in for ``_hdbscan_labels``: ten rows per cluster, or ``labels``."""

    def __init__(self) -> None:
        self.labels: np.ndarray | None = None
        self.calls: list[np.ndarray] = []

    def __call__(self, reduced: np.ndarray, config: ClusteringConfig) -> np.ndarray:
        self.calls.append(np.array(reduced))
        return np.arange(len(reduced)) // 10 if self.labels is None else self.labels


@pytest.fixture
def reducer(monkeypatch: pytest.MonkeyPatch) -> _FakeReducer:
    fake = _FakeReducer()
    monkeypatch.setattr(core, "_umap_reduce", fake)
    return fake


@pytest.fixture
def clusterer(monkeypatch: pytest.MonkeyPatch) -> _FakeClusterer:
    fake = _FakeClusterer()
    monkeypatch.setattr(core, "_hdbscan_labels", fake)
    return fake


@pytest.mark.usefixtures("reducer", "clusterer")
def test_returns_one_plain_label_and_point_per_row() -> None:
    """numpy scalars would break the BSON writer and ``json.dumps``."""

    embeddings = np.arange(30 * 8, dtype=np.float32).reshape(30, 8)

    result = reduce_and_cluster(embeddings, _config())

    assert result.labels == [0] * 10 + [1] * 10 + [2] * 10
    assert result.coords == [(row[0], row[1]) for row in embeddings]
    assert type(result.labels[0]) is int
    assert type(result.coords[0][0]) is float


def test_the_picture_is_a_second_fit_on_the_raw_embeddings(
    reducer: _FakeReducer, clusterer: _FakeClusterer
) -> None:
    """Projecting the clustered space again would compound its distortion."""

    embeddings = np.arange(30 * 8, dtype=float).reshape(30, 8)

    reduce_and_cluster(embeddings, _config())

    assert [n_components for _, n_components in reducer.calls] == [5, 2]
    assert all(np.array_equal(fitted, embeddings) for fitted, _ in reducer.calls)
    assert [reduced.shape for reduced in clusterer.calls] == [(30, 5)]


def test_a_corpus_below_the_cluster_size_is_refused_before_any_fit(
    reducer: _FakeReducer, clusterer: _FakeClusterer
) -> None:
    with pytest.raises(ValueError, match="14 embeddings < min_cluster_size 15"):
        reduce_and_cluster(np.zeros((14, 8)), _config(min_cluster_size=15))

    assert reducer.calls == clusterer.calls == []


@pytest.mark.usefixtures("reducer")
def test_every_outlier_code_becomes_plain_noise(clusterer: _FakeClusterer) -> None:
    """scikit-learn labels infinite rows ``-2`` and NaN rows ``-3``."""

    clusterer.labels = np.array([-2, -3, 0, 0, -1] * 4)

    result = reduce_and_cluster(np.zeros((20, 8)), _config())

    assert result.labels == [-1, -1, 0, 0, -1] * 4


@pytest.mark.usefixtures("reducer", "clusterer")
def test_a_non_finite_projection_is_rejected() -> None:
    """``json.dumps`` writes a bare ``NaN``, which the browser cannot parse."""

    embeddings = np.zeros((20, 8))
    embeddings[3, 1], embeddings[7, 0] = np.nan, np.inf

    with pytest.raises(ValueError, match="non-finite coordinates for 2 "):
        reduce_and_cluster(embeddings, _config())


@pytest.mark.parametrize("rows,expected", [(8, 7), (15, 14), (100, 15)])
def test_n_neighbors_is_clamped_below_the_corpus_size(
    monkeypatch: pytest.MonkeyPatch, rows: int, expected: int
) -> None:
    received: dict[str, Any] = {}

    class _Umap:
        def __init__(self, **kwargs: Any) -> None:
            received.update(kwargs)

        def fit_transform(self, embeddings: np.ndarray) -> np.ndarray:
            return np.zeros((len(embeddings), 2))

    module = ModuleType("umap")
    module.UMAP = _Umap  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "umap", module)

    core._umap_reduce(np.zeros((rows, 4)), n_components=2, config=_config())

    assert received["n_neighbors"] == expected


_LABELLED_POINTS = st.lists(
    st.tuples(
        st.integers(min_value=NOISE_LABEL, max_value=4),
        st.tuples(st.floats(-100, 100), st.floats(-100, 100)),
    ),
    max_size=30,
)


@given(_LABELLED_POINTS)
def test_the_cluster_summaries_partition_the_rows(
    rows: list[tuple[int, tuple[float, float]]],
) -> None:
    labels = [label for label, _ in rows]
    coords = np.array([point for _, point in rows], dtype=float).reshape(-1, 2)

    sizes = cluster_sizes(labels)
    centroids = cluster_centroids_2d(coords, labels)

    assert sum(sizes.values()) + noise_count(labels) == len(rows)
    assert set(sizes) == set(centroids) == set(labels) - {NOISE_LABEL}
    for cluster_id, centroid in centroids.items():
        members = coords[np.array(labels) == cluster_id]
        assert np.all(members.min(axis=0) - 1e-9 <= centroid)
        assert np.all(centroid <= members.max(axis=0) + 1e-9)


def test_a_centroid_is_the_mean_of_its_members() -> None:
    coords = [(0.0, 0.0), (0.0, 0.0), (3.0, 6.0), (10.0, 10.0), (-5.0, 5.0)]

    assert cluster_centroids_2d(coords, [0, 0, 0, 1, -1]) == {
        0: (1.0, 2.0),
        1: (10.0, 10.0),
    }


@pytest.mark.slow
def test_the_real_recipe_finds_one_cluster_per_blob_and_repeats_itself() -> None:
    rng = np.random.default_rng(0)
    centers = rng.normal(size=(3, 32))
    centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    points = np.concatenate(
        [center + 0.05 * rng.normal(size=(40, 32)) for center in centers]
    )

    first = reduce_and_cluster(points, _config(min_cluster_size=10))
    second = reduce_and_cluster(points, _config(min_cluster_size=10))

    per_blob = [set(first.labels[start : start + 40]) - {-1} for start in (0, 40, 80)]
    assert [len(labels) for labels in per_blob] == [1, 1, 1]
    assert len(set.union(*per_blob)) == 3
    assert first == second
