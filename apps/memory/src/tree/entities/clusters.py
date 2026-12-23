"""The ``memory_clusters`` collection: one row per **Memory cluster**.

Clusters are not nodes in ``memory``, because they would show up in search
results and in the graph tools.
"""

from __future__ import annotations

from datetime import datetime

from beanie import Document as BeanieDocument
from beanie import PydanticObjectId
from pydantic import BaseModel, Field, field_validator
from pymongo import IndexModel

MEMORY_CLUSTERS_COLLECTION = "memory_clusters"


def build_cluster_id(user_id: PydanticObjectId, cluster_id: int) -> str:
    return f"{user_id}:cluster:{cluster_id}"


class ClusterCentroid(BaseModel):
    """The mean ``viz.x`` and ``viz.y`` of a cluster's members.

    It is not the cluster's centre in the embedding space.
    """

    x: float = Field(description="Centroid x in the 2-D Embedding map space.")
    y: float = Field(description="Centroid y in the 2-D Embedding map space.")


class MemoryCluster(BeanieDocument):
    """One HDBSCAN cluster of a user's **Child chunk** embeddings."""

    id: str

    user_id: PydanticObjectId = Field(
        description="Tenant scope. Read via the compound (user_id, run_id) index.",
    )
    run_id: str = Field(
        description=(
            "The Clustering run that produced this row (the Prefect flow-run "
            "id). Chunks whose viz.run_id differs are stale and are omitted "
            "from the Embedding map."
        ),
    )
    cluster_id: int = Field(
        description=(
            "HDBSCAN label, unique per run and per user. Noise (-1) never gets "
            "a row — it is stored on the chunk only."
        ),
    )
    label: str = Field(
        description=(
            "Plain 'Cluster N' name, N = the cluster's size rank in this run "
            "(1 = largest). No LLM: names are per run and may renumber."
        ),
    )
    size: int = Field(
        ge=1,
        description="Number of child chunks assigned to this cluster in this run.",
    )
    centroid: ClusterCentroid = Field(
        description="Cluster centre in Embedding map space; where the legend points.",
    )
    config_fingerprint: str | None = Field(
        default=None,
        description=(
            "Hash of the run's UMAP / HDBSCAN config. A re-run is skipped "
            "(cached) only while it matches; None on rows written before the "
            "cache existed (they recluster once)."
        ),
    )
    created_at: datetime = Field(
        description="When the row was written. Timezone-aware UTC.",
    )

    @field_validator("cluster_id", mode="after")
    @classmethod
    def _reject_noise(cls, value: int) -> int:
        """Reject ``-1``, the HDBSCAN label for noise.

        This check replaces a ``ge=0`` constraint so that the error can say why.
        """

        if value < 0:
            raise ValueError(
                "cluster_id must be >= 0: HDBSCAN noise (-1) is stored on the "
                f"chunk and never gets a memory_clusters row; got {value}"
            )
        return value

    @field_validator("created_at", mode="after")
    @classmethod
    def _require_tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError(
                f"created_at must be timezone-aware (UTC); got naive datetime {value!r}"
            )
        return value

    class Settings:
        name = MEMORY_CLUSTERS_COLLECTION
        indexes = [
            IndexModel(
                [("user_id", 1), ("run_id", 1)],
                name="user_run",
            ),
        ]
