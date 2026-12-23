"""Document-shard fan-out helpers for the memory extraction coordinator."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from beanie import PydanticObjectId
from prefect import get_run_logger

from tree.entities.memory import MEMORY_COLLECTION
from tree.entities.documents import Document

from tree.sharding import (
    _partition_into_shards,
    _shard_failure_reason,
)

logger = logging.getLogger(__name__)

__all__ = [
    "FanOutStats",
    "_fan_out_extraction",
    "_partition_into_shards",
    "_resolve_pending_document_ids",
]

_WORKER_DEPLOYMENT = "memory-extract-etl-worker/memory-extract-etl-worker"


def _get_run_logger() -> logging.Logger:
    """Return the Prefect run logger, or the module logger outside a flow run.

    Unit tests call the helpers outside a flow run and read the logs from
    ``caplog``.
    """

    try:
        return get_run_logger()  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return logger


@dataclass
class FanOutStats:
    """Shard counts of one fan-out.

    ``failures`` maps the index of a failed shard to its failure message.
    """

    shards_total: int = 0
    succeeded: int = 0
    failed: int = 0
    failures: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "shards_total": self.shards_total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "failures": self.failures,
        }


async def _resolve_pending_document_ids(
    *,
    database: Any,
    user_id: PydanticObjectId,
) -> list[str]:
    """Return the ids of the user's documents that are not ingested yet.

    ``Document`` has no status flag. A document is ingested when a memory
    row lists its id in ``sources``. Documents without ``content`` are
    skipped. The ids are sorted so that the shard order is the same on
    every run.
    """

    kg = database[MEMORY_COLLECTION]
    ingested: set[PydanticObjectId] = set()
    cursor = kg.find({"user_id": user_id, "sources": {"$ne": []}}, {"sources": 1})
    async for row in cursor:
        for src in row.get("sources", []) or []:
            ingested.add(src)

    pending: list[str] = []
    doc_cursor = Document.find({"user_id": user_id, "content": {"$ne": None}})
    async for doc in doc_cursor:
        if doc.id not in ingested:
            pending.append(str(doc.id))

    pending.sort()
    return pending


async def _fan_out_extraction(
    *,
    user_id: PydanticObjectId,
    shards: list[list[str]],
    run_deployment: Any,
    opik_trace_headers: dict[str, str] | None = None,
) -> FanOutStats:
    """Dispatch one worker run per shard and isolate the failure of each shard.

    A shard succeeds only when its flow run comes back completed, because
    ``run_deployment`` returns a failed, crashed or cancelled run instead of
    raising. Every worker gets ``opik_trace_headers`` so that the whole run
    shows as one Opik trace.
    """

    log = _get_run_logger()
    stats = FanOutStats(shards_total=len(shards))

    if not shards:
        log.info("extraction fan-out: 0 shards — nothing to do (no-op)")
        return stats

    worker_params: dict[str, Any] = {}
    if opik_trace_headers is not None:
        worker_params["opik_trace_headers"] = opik_trace_headers

    results = await asyncio.gather(
        *[
            run_deployment(
                _WORKER_DEPLOYMENT,
                parameters={
                    "user_id": str(user_id),
                    "document_ids": shard,
                    **worker_params,
                },
            )
            for shard in shards
        ],
        return_exceptions=True,
    )

    for idx, result in enumerate(results):
        failure = _shard_failure_reason(result)
        if failure is not None:
            stats.failed += 1
            stats.failures[str(idx)] = failure
            log.error(
                "extraction fan-out: shard %d FAILED (isolated): %s",
                idx,
                failure,
                exc_info=result if isinstance(result, BaseException) else None,
            )
            continue
        stats.succeeded += 1

    log.info(
        "extraction fan-out: shards_total=%d succeeded=%d failed=%d",
        stats.shards_total,
        stats.succeeded,
        stats.failed,
    )

    return stats
