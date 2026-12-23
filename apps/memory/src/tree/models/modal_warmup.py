"""Wait out a Modal cold start.

A Modal server that scaled to zero answers ``/health`` with 503 in about a
second, and the requests make it boot. One request with a long timeout
therefore never works, and this module polls.

This module imports neither ``tree.config`` nor the ``modal`` SDK, which keeps
MCP boot fast.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterator

import aiohttp
import openai

from tree.models.exceptions import ExtractionError, ModelError

logger = logging.getLogger(__name__)

POLL_TIMEOUT_S = 10.0

INITIAL_INTERVAL_S = 5.0
BACKOFF_FACTOR = 1.5
MAX_INTERVAL_S = 15.0

COLD_CALL_ERRORS: tuple[type[Exception], ...] = (
    openai.InternalServerError,
    openai.APIConnectionError,
)

Fetch = Callable[[str, dict[str, str], float], Awaitable[int]]

_NO_RESPONSE = "no response"


async def _get_status(url: str, headers: dict[str, str], timeout_s: float) -> int:
    async with aiohttp.ClientSession(headers=headers, trust_env=True) as session:
        async with session.get(
            url, timeout=aiohttp.ClientTimeout(total=timeout_s)
        ) as response:
            return response.status


async def poll_health(
    url: str,
    headers: dict[str, str],
    *,
    deadline_s: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    fetch: Fetch = _get_status,
) -> float:
    """Poll ``url`` until it answers 200, and return the elapsed seconds.

    A 5xx, a refused connection or a timeout means that the server is still
    booting. Any other result ends the poll after one attempt, because waiting
    does not fix it.

    Args:
        headers: Sent with every request. They hold the **Proxy token**, so
            never log them.
        deadline_s: Total budget in seconds.

    Raises:
        ModelError: The server gave an answer that waiting cannot fix.
        ExtractionError: The server was still cold at the deadline.
            ``status_code`` is ``None`` when the last result was a transport
            error.
    """

    start = clock()
    intervals = _schedule()
    last_label, last_status = _NO_RESPONSE, None
    logger.info("Warming %s — polling for up to %.0fs", url, deadline_s)

    while clock() - start < deadline_s:
        try:
            status = await fetch(url, headers, POLL_TIMEOUT_S)
        except (TimeoutError, aiohttp.ClientConnectionError) as exc:
            last_label, last_status = _describe(exc), None
        except aiohttp.ClientError as exc:
            raise ModelError(
                f"Health poll of {url} raised {_describe(exc)} — not a cold "
                "start, giving up after 1 attempt."
            ) from exc
        else:
            if status == 200:
                elapsed = clock() - start
                logger.info("Warm: %s answered HTTP 200 after %.0fs", url, elapsed)
                return elapsed
            if not 500 <= status < 600:
                raise ModelError(_fail_fast_message(url, status))
            last_label, last_status = f"HTTP {status}", status

        logger.info(
            "Still cold (%s) at %s — %.0fs/%.0fs",
            last_label,
            url,
            clock() - start,
            deadline_s,
        )
        wait = max(0.0, min(next(intervals), deadline_s - (clock() - start)))
        if wait > 0:
            await sleep(wait)

    raise ExtractionError(
        f"Health poll of {url} gave up after {clock() - start:.0f}s (deadline "
        f"{deadline_s:.0f}s); last result: {last_label}",
        status_code=last_status,
    )


class WarmGate:
    """The warm state of one server.

    ``warmed`` is a hint. Modal scales an idle server back to zero, so a call can
    find it cold again.

    ``warm`` must be all-or-nothing. It runs again after a cold answer and after
    a change of event loop.
    """

    def __init__(self, warm: Callable[[], Awaitable[None]], label: str) -> None:
        self._warm = warm
        self._label = label
        self.warmed = False
        self._lock = asyncio.Lock()
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    async def ensure_warm(self) -> None:
        """Run ``warm`` once per warm period, however many callers wait.

        A failure leaves the gate cold, and the next call tries again.
        """

        lock = self._loop_lock()
        if self.warmed:
            return
        async with lock:
            if self.warmed:
                return
            await self._warm()
            self.warmed = True

    async def call[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        """Run ``fn`` on a warm server, with one re-warm and one retry if it is cold.

        ``APITimeoutError`` is a subclass of ``APIConnectionError``, so its handler
        must come first. A cold server answers 503 in about a second, so a timeout
        means that the server is alive and slow. A re-warm would only double the
        wait.

        Concurrent callers share one re-warm and one warning. Do not await between
        the read of ``warmed`` and its reset.

        Raises:
            openai.APITimeoutError: The server is slow.
            ExtractionError: The retry was cold too, or the re-warm hit its
                deadline.
            ModelError: The re-warm failed on something that waiting cannot fix.
        """

        await self.ensure_warm()
        try:
            return await fn()
        except openai.APITimeoutError:
            raise
        except COLD_CALL_ERRORS as exc:
            label = _cold_label(exc)
            if self.warmed:
                logger.warning(
                    "Cold again: %s answered %s — re-warming once", self._label, label
                )
            self.warmed = False
            await self._rewarm(label)
            return await self._retry(fn)

    async def _rewarm(self, label: str) -> None:
        try:
            await self.ensure_warm()
        except ExtractionError as exc:
            raise ExtractionError(
                f"re-warm of {self._label} after {label} failed: {exc}",
                status_code=exc.status_code,
            ) from exc
        except ModelError as exc:
            raise ModelError(
                f"re-warm of {self._label} after {label} failed: {exc}"
            ) from exc

    async def _retry[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        try:
            result = await fn()
        except openai.APITimeoutError:
            raise
        except COLD_CALL_ERRORS as exc:
            raise ExtractionError(
                f"{self._label} still answered {_cold_label(exc)} after one re-warm",
                status_code=_cold_status(exc),
            ) from exc
        logger.info("Warm again: %s answered after one re-warm", self._label)
        return result

    def _loop_lock(self) -> asyncio.Lock:
        """Return a lock for the running event loop.

        An ``asyncio.Lock`` works on one loop only, and one gate can outlive an
        ``asyncio.run``. ``warmed`` is reset too, because the HTTP pool that ``warm``
        built belongs to the old loop.
        """

        loop = asyncio.get_running_loop()
        if self._lock_loop is not loop:
            self._lock, self._lock_loop = asyncio.Lock(), loop
            self.warmed = False
        return self._lock


def _schedule() -> Iterator[float]:
    interval = INITIAL_INTERVAL_S
    while True:
        yield interval
        interval = min(interval * BACKOFF_FACTOR, MAX_INTERVAL_S)


def _fail_fast_message(url: str, status: int) -> str:
    message = (
        f"Health poll of {url} returned HTTP {status} — not a cold start, "
        "giving up after 1 attempt."
    )
    if status in (401, 403):
        message += " Check MODAL_PROXY_TOKEN_ID and MODAL_PROXY_TOKEN_SECRET in .env."
    return message


def _describe(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _cold_label(exc: Exception) -> str:
    status = _cold_status(exc)
    return f"HTTP {status}" if status is not None else type(exc).__name__


def _cold_status(exc: Exception) -> int | None:
    return exc.status_code if isinstance(exc, openai.APIStatusError) else None
