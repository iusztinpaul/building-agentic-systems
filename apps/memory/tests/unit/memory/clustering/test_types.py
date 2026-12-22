"""The invariants the clustering transit shapes refuse to break."""

from typing import Any

import pytest
from pydantic import ValidationError

from tree.memory.clustering.types import ClusteringResult, EmbeddingMap, MapPoint


def _point(chunk_id: str) -> MapPoint:
    return MapPoint(
        chunk_id=chunk_id,
        x=0.0,
        y=0.0,
        cluster_id=0,
        title=None,
        heading_path=[],
        snippet="",
    )


def _map_fields(**overrides: Any) -> dict[str, Any]:
    """A valid map: 2 points of a run that placed 5 of 10 children."""

    return {
        "run_id": "run-1",
        "clusters": [],
        "points": [_point("c0"), _point("c1")],
        "total_children": 10,
        "unclustered": 5,
        "clustered": 5,
        "noise": 0,
        "plotted_documents": 1,
        "total_documents": 3,
        **overrides,
    }


def test_labels_and_coordinates_must_describe_the_same_rows() -> None:
    with pytest.raises(ValidationError):
        ClusteringResult(labels=[0], coords=[])


@pytest.mark.parametrize(
    ("counts", "message"),
    [
        ({"clustered": 1}, "<= clustered <= total_children"),
        ({"clustered": 11}, "<= clustered <= total_children"),
        ({"noise": 6}, "noise must be between 0 and clustered"),
        ({"plotted_documents": 4}, "plotted_documents must be between"),
    ],
)
def test_the_map_rejects_counts_that_do_not_nest(
    counts: dict[str, int], message: str
) -> None:
    EmbeddingMap(**_map_fields())

    with pytest.raises(ValidationError, match=message):
        EmbeddingMap(**_map_fields(**counts))


def test_the_map_rejects_a_point_that_no_run_placed() -> None:
    with pytest.raises(ValidationError, match="no Clustering run"):
        EmbeddingMap(**_map_fields(run_id=None))
