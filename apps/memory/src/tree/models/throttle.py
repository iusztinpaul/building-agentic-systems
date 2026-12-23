"""The rate limit and HTTP 429 backoff that every remote embedding client shares.

The backoff outlasts a free-tier window of 3 requests per minute, and still
reports a real outage within minutes.
"""

import asyncio
import logging

import httpx
from prefect.concurrency.asyncio import (
    AcquireConcurrencySlotTimeoutError,
    ConcurrencySlotAcquisitionError,
    rate_limit,
)
from prefect.exceptions import PrefectHTTPStatusError

from tree.config.app_config import app_config

logger = logging.getLogger(__name__)

EMBEDDING_LIMIT = "embedding-requests"

LEGACY_EMBEDDING_LIMIT = "voyage-embeddings"

RATE_LIMIT_BACKOFF_SECONDS: tuple[float, ...] = (
    2.0,
    4.0,
    8.0,
    16.0,
    30.0,
    60.0,
    60.0,
    60.0,
)

_LIMITER_UNAVAILABLE = (
    ConcurrencySlotAcquisitionError,
    AcquireConcurrencySlotTimeoutError,
    PrefectHTTPStatusError,
    httpx.HTTPError,
)


async def acquire_embedding_slot() -> None:
    """Acquire one ``embedding-requests`` slot, a limit shared by all flow runs.

    Call this right before each POST attempt and inside the 429 backoff loop, so
    that every retry takes a new slot. Do not call it for empty input.

    The limiter is optional. When it is missing, unreachable or slow, the request
    proceeds, and the client's own 429 backoff protects the quota. The warning
    logs the cause because the message of Prefect's wrapper is generic.

    ``asyncio.wait_for`` is needed because Prefect starts its own timeout only
    when the request reaches the head of its queue. Prefect gets the same timeout
    so that the queue drains after a hung request.

    ``AcquireConcurrencySlotTimeoutError`` is a ``TimeoutError``, so the
    ``_LIMITER_UNAVAILABLE`` clause must come first.
    """

    bound = app_config.concurrency.embedding_slot_acquire_timeout_seconds
    try:
        await asyncio.wait_for(
            rate_limit(EMBEDDING_LIMIT, occupy=1, timeout_seconds=bound, strict=False),
            timeout=bound,
        )
    except _LIMITER_UNAVAILABLE as exc:
        detail = str(exc.__cause__ or "") or str(exc)
        logger.warning(
            "Prefect rate limiter %r unavailable: %s — embedding without throttle",
            EMBEDDING_LIMIT,
            detail,
        )
    except TimeoutError:
        logger.warning(
            "Prefect rate limiter %r unavailable: no reply within %s s"
            " — embedding without throttle",
            EMBEDDING_LIMIT,
            bound,
        )
