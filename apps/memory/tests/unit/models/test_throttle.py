"""Unit tests for :func:`tree.models.throttle.acquire_embedding_slot`.

The slot is a courtesy to the shared key, not the quota guard. A limiter that
cannot be REACHED (auth, connection, timeout) logs one WARNING and lets the
caller embed; anything else is a bug and propagates.
"""

import asyncio
import logging
import time
from unittest.mock import AsyncMock

import httpx
import pytest
from prefect.concurrency.asyncio import (
    AcquireConcurrencySlotTimeoutError,
    ConcurrencySlotAcquisitionError,
)
from pytest_mock import MockerFixture

from tree.config.app_config import app_config
from tree.models.throttle import EMBEDDING_LIMIT, acquire_embedding_slot


def _fail_open_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "embedding without throttle" in record.getMessage()
    ]


def _timeout() -> AcquireConcurrencySlotTimeoutError:
    """A timeout as prefect raises it: chained to a message-less ``TimeoutError``."""

    error = AcquireConcurrencySlotTimeoutError("timed out after 5.0 second(s)")
    error.__cause__ = TimeoutError()
    return error


async def test_a_reachable_limiter_takes_one_slot_and_tolerates_an_absent_limit(
    mocker: MockerFixture, caplog: pytest.LogCaptureFixture
) -> None:
    rate_limit = mocker.patch("tree.models.throttle.rate_limit", new_callable=AsyncMock)

    await acquire_embedding_slot()

    rate_limit.assert_awaited_once_with(
        EMBEDDING_LIMIT,
        occupy=1,
        timeout_seconds=app_config.concurrency.embedding_slot_acquire_timeout_seconds,
        strict=False,
    )
    assert _fail_open_warnings(caplog) == []


async def test_a_hanging_limiter_fails_open_within_the_acquire_bound(
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def hang(*args: object, **kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(
        app_config.concurrency, "embedding_slot_acquire_timeout_seconds", 0.05
    )
    mocker.patch("tree.models.throttle.rate_limit", side_effect=hang)

    started = time.monotonic()
    await acquire_embedding_slot()

    assert time.monotonic() - started < 1.0
    assert len(_fail_open_warnings(caplog)) == 1


async def test_a_throttling_wait_inside_the_bound_is_not_cut_short(
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    acquired: list[bool] = []

    async def busy_slot(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(0.1)
        acquired.append(True)

    monkeypatch.setattr(
        app_config.concurrency, "embedding_slot_acquire_timeout_seconds", 2.0
    )
    mocker.patch("tree.models.throttle.rate_limit", side_effect=busy_slot)

    await acquire_embedding_slot()

    assert acquired == [True]
    assert _fail_open_warnings(caplog) == []


async def test_a_stale_api_key_warns_once_naming_the_401(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    limiter_401: ConcurrencySlotAcquisitionError,
) -> None:
    """The warning carries the CAUSE, not prefect's generic wrapper."""

    mocker.patch("tree.models.throttle.rate_limit", side_effect=limiter_401)

    await acquire_embedding_slot()

    (warning,) = _fail_open_warnings(caplog)
    assert "401 Unauthorized" in warning


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (_timeout(), "timed out after 5.0"),
        (httpx.ConnectError("Connection refused"), "Connection refused"),
    ],
    ids=["acquire-timeout", "unwrapped-client-error"],
)
async def test_an_unreachable_limiter_warns_once_and_returns(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    detail: str,
) -> None:
    mocker.patch("tree.models.throttle.rate_limit", side_effect=error)

    await acquire_embedding_slot()

    (warning,) = _fail_open_warnings(caplog)
    assert detail in warning


async def test_any_other_limiter_exception_propagates(mocker: MockerFixture) -> None:
    mocker.patch(
        "tree.models.throttle.rate_limit", side_effect=RuntimeError("limiter bug")
    )

    with pytest.raises(RuntimeError, match="limiter bug"):
        await acquire_embedding_slot()
