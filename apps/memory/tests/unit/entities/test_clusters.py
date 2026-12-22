"""``MemoryCluster`` ids and the rows its validators refuse."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from beanie import PydanticObjectId
from pydantic import ValidationError

from tree.entities.clusters import ClusterCentroid, MemoryCluster, build_cluster_id


def _cluster(**overrides: Any) -> MemoryCluster:
    user_id = PydanticObjectId()
    fields = {
        "id": build_cluster_id(user_id, 0),
        "user_id": user_id,
        "run_id": "run-1",
        "cluster_id": 0,
        "label": "Cluster 1",
        "size": 3,
        "centroid": ClusterCentroid(x=0.0, y=0.0),
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    return MemoryCluster(**{**fields, **overrides})


def test_the_id_is_scoped_to_the_tenant() -> None:
    user_id = PydanticObjectId()

    assert build_cluster_id(user_id, 3) == f"{user_id}:cluster:3"


async def test_the_first_cluster_is_a_row_but_noise_is_not() -> None:
    assert _cluster(cluster_id=0).cluster_id == 0

    with pytest.raises(ValidationError, match="noise"):
        _cluster(cluster_id=-1)


async def test_a_naive_created_at_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        _cluster(created_at=datetime(2026, 1, 1))
