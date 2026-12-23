"""Shard helpers shared by the data and memory coordinators.

They live outside both packages because neither may import the other.

Only a coordinator may dispatch workers. A worker that waits for another worker
holds a slot of the ``serve(limit)`` pool, so enough of them would deadlock it.
"""

from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


def _partition_into_shards(items: list[T], num_shards: int) -> list[list[T]]:
    """Split ``items`` into ``min(num_shards, len(items))`` contiguous shards.

    Shard sizes differ by at most one, and the larger shards come first. Six items
    in four shards give the sizes 2, 2, 1, 1.
    """

    n = len(items)
    if n == 0:
        return []

    effective = min(num_shards, n)
    base, remainder = divmod(n, effective)

    shards: list[list[T]] = []
    start = 0
    for i in range(effective):
        size = base + (1 if i < remainder else 0)
        shards.append(items[start : start + size])
        start += size
    return shards


def _shard_failure_reason(result: Any) -> str | None:
    """Return why a settled shard dispatch failed, or ``None`` if it completed.

    ``run_deployment`` returns a failed, crashed or cancelled run instead of
    raising, so the state of the run is checked too. A run without a state counts
    as a failure.
    """

    if isinstance(result, BaseException):
        return str(result) or type(result).__name__

    state = getattr(result, "state", None)
    if state is None:
        return "flow run reported no terminal state"
    if state.is_completed():
        return None

    detail = f" ({state.message})" if state.message else ""
    return f"flow run finished in state {state.name}{detail}"
