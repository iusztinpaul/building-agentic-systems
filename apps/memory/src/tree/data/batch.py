"""Per-item failure isolation for the **ETL-phase task**s."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from pydantic import BaseModel

from tree.config.app_config import app_config
from tree.flow_runs import PartialIngestError

logger = logging.getLogger(__name__)

_ITEMS_FAILED_PATTERN = re.compile(
    rf"{PartialIngestError.__name__}: items_failed=(\d+);"
)
_ITEM_REPR_MAX_CHARS = 200


class ItemFailureTally(BaseModel):
    """Failures of the items that :func:`gather_isolated` dropped.

    The tally is mutable on purpose. Prefect copies the context into tasks and
    inline subflows, and each copy must update the same object.
    """

    count: int = 0
    first_error: str | None = None


_ACTIVE_TALLY: ContextVar[ItemFailureTally | None] = ContextVar(
    "item_failure_tally", default=None
)


@contextmanager
def track_item_failures() -> Iterator[ItemFailureTally]:
    """Tally every item that :func:`gather_isolated` drops inside the block."""

    tally = ItemFailureTally()
    token = _ACTIVE_TALLY.set(tally)
    try:
        yield tally
    finally:
        _ACTIVE_TALLY.reset(token)


def item_failures_message(tally: ItemFailureTally) -> str:
    """Build the failure message that :func:`parse_items_failed` reads back.

    The data worker and its **Coordinator** run in separate processes and flow
    results are not persisted, so the run's state message carries the count.
    """

    return f"items_failed={tally.count}; first: {tally.first_error}"


def parse_items_failed(message: str) -> int | None:
    """Return the item count of a partial ingest, or ``None`` for any other failure.

    Prefect puts its own text before the raised message. The pattern includes the
    error type, so a crashed run that only mentions ``items_failed=0`` does not
    match. A worker never raises for zero failed items, so a count below 1 is
    not a partial ingest.
    """

    match = _ITEMS_FAILED_PATTERN.search(message)
    if match is None:
        return None
    count = int(match.group(1))
    return count if count >= 1 else None


def _describe_failure(item: object, error: BaseException) -> str:
    if str(error):
        return f"{type(error).__name__}: {error}"
    return f"{type(error).__name__} on {repr(item)[:_ITEM_REPR_MAX_CHARS]}"


async def gather_isolated[T, R](
    items: list[T],
    work: Callable[[T], Awaitable[R | None]],
    *,
    concurrency: int | None = None,
) -> tuple[list[R], int]:
    """Run ``work`` over the items and isolate the failure of each one.

    Returns the results in input order and the number of failed items. A failed
    item is logged, dropped, and added to the active :class:`ItemFailureTally`.
    A ``None`` result means a duplicate. It is dropped and is not a failure.

    Only an error outside this function fails the calling task. Prefect then
    retries the whole **Batch**, which is safe because every load skips the
    ``(user_id, source_uri)`` pairs that are already stored.
    """

    cap = app_config.data.concurrency if concurrency is None else concurrency
    if cap < 1:
        raise ValueError(f"gather_isolated: concurrency must be >= 1, got {cap}")
    semaphore = asyncio.Semaphore(cap)

    async def _bounded(item: T) -> R | None:
        async with semaphore:
            return await work(item)

    results = await asyncio.gather(
        *[_bounded(item) for item in items], return_exceptions=True
    )

    successes: list[R] = []
    failures = 0
    first_error: str | None = None
    for item, result in zip(items, results, strict=True):
        if isinstance(result, BaseException):
            failures += 1
            first_error = first_error or _describe_failure(item, result)
            logger.warning("Batch element failed; skipping: %r", item, exc_info=result)
        elif result is not None:
            successes.append(result)

    tally = _ACTIVE_TALLY.get()
    if tally is not None and failures:
        tally.count += failures
        tally.first_error = tally.first_error or first_error

    return successes, failures
