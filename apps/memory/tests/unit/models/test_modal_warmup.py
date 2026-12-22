"""Unit tests for :mod:`tree.models.modal_warmup`: the poller that waits out a
Modal cold start, and the :class:`WarmGate` both Modal clients compose.

``fetch``, ``sleep`` and ``clock`` are injected, so no test waits or connects.
"""

import asyncio
import logging
from typing import Any

import aiohttp
import httpx
import openai
import pytest
from multidict import CIMultiDict, CIMultiDictProxy
from pytest_mock import MockerFixture
from yarl import URL

from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_warmup import (
    INITIAL_INTERVAL_S,
    MAX_INTERVAL_S,
    POLL_TIMEOUT_S,
    WarmGate,
    poll_health,
)

_HEADERS = {"Authorization": "Bearer wk-1.ws-2"}
_URL = "https://acme--embed.modal.run/health"
_REQUEST = httpx.Request("POST", "https://acme--embed.modal.run/v1/embeddings")


class _Server:
    """A polled server on a clock that only moves when the poller sleeps.

    Serves ``outcomes`` in order, an ``int`` as an HTTP status and an exception
    as a raise, then repeats the last one for ever.
    """

    def __init__(self, *outcomes: int | Exception) -> None:
        self._outcomes = list(outcomes)
        self.now = 0.0
        self.sleeps: list[float] = []
        self.calls: list[tuple[str, dict[str, str], float]] = []

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    async def _fetch(self, url: str, headers: dict[str, str], timeout_s: float) -> int:
        self.calls.append((url, headers, timeout_s))
        outcome = (
            self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def poll(self, deadline_s: float = 600.0) -> float:
        return await poll_health(
            _URL,
            _HEADERS,
            deadline_s=deadline_s,
            sleep=self._sleep,
            clock=lambda: self.now,
            fetch=self._fetch,
        )


def _too_many_redirects() -> aiohttp.TooManyRedirects:
    url = URL(_URL)
    info = aiohttp.RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url)
    return aiohttp.TooManyRedirects(info, ())


class TestPollHealth:
    async def test_a_warm_server_costs_one_authenticated_get_and_no_wait(self) -> None:
        server = _Server(200)

        assert await server.poll() == 0.0

        assert server.calls == [(_URL, _HEADERS, POLL_TIMEOUT_S)]
        assert server.sleeps == []

    async def test_a_booting_server_is_polled_on_a_capped_backoff(self) -> None:
        server = _Server(*[503] * 8, 200)

        assert await server.poll() == server.now == sum(server.sleeps)

        assert len(server.calls) == 9
        assert server.sleeps[0] == INITIAL_INTERVAL_S
        assert server.sleeps == sorted(server.sleeps)
        assert len(set(server.sleeps)) > 2
        assert server.sleeps[-1] == MAX_INTERVAL_S

    async def test_transport_failures_are_a_booting_container(self) -> None:
        server = _Server(
            aiohttp.ClientConnectionError("connection refused"),
            TimeoutError("timed out"),
            200,
        )

        await server.poll()

        assert len(server.calls) == 3

    @pytest.mark.parametrize(
        "outcome",
        [
            401,
            404,
            302,
            _too_many_redirects(),
            aiohttp.ClientPayloadError("truncated body"),
        ],
        ids=["401", "404", "302", "redirect-loop", "payload-error"],
    )
    async def test_what_waiting_cannot_fix_fails_after_one_attempt(
        self, outcome: int | Exception
    ) -> None:
        """Exactly ``ModelError``: its subclass means "retry me"."""

        server = _Server(outcome)

        with pytest.raises(ModelError) as exc_info:
            await server.poll()

        assert type(exc_info.value) is ModelError
        assert len(server.calls) == 1
        assert server.sleeps == []

    @pytest.mark.parametrize("status", [401, 403])
    async def test_an_auth_failure_names_the_proxy_token_variables(
        self, status: int
    ) -> None:
        with pytest.raises(ModelError, match="MODAL_PROXY_TOKEN_ID"):
            await _Server(status).poll()

    @pytest.mark.parametrize("deadline_s", [1.0, 12.0, 600.0])
    async def test_a_spent_deadline_is_retryable_and_never_overshot(
        self, deadline_s: float
    ) -> None:
        server = _Server(503)

        with pytest.raises(ExtractionError) as exc_info:
            await server.poll(deadline_s)

        assert exc_info.value.status_code == 503
        assert server.now == deadline_s

    async def test_a_deadline_spent_on_transport_errors_carries_no_status(
        self,
    ) -> None:
        with pytest.raises(ExtractionError) as exc_info:
            await _Server(aiohttp.ClientConnectionError("refused")).poll(60.0)

        assert exc_info.value.status_code is None

    async def test_the_token_is_never_logged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG):
            await _Server(503, 200).poll()

        assert _URL in caplog.text
        assert "ws-2" not in caplog.text

    async def test_the_default_fetch_authenticates_and_honours_the_proxy_environment(
        self, mocker: MockerFixture
    ) -> None:
        """aiohttp ignores ``HTTPS_PROXY`` unless ``trust_env=True``."""

        session_cls = mocker.patch.object(aiohttp, "ClientSession")
        session = session_cls.return_value.__aenter__.return_value
        session.get = mocker.MagicMock()
        session.get.return_value.__aenter__.return_value.status = 200

        await poll_health(_URL, _HEADERS, deadline_s=600.0)

        session_cls.assert_called_once_with(headers=_HEADERS, trust_env=True)
        assert session.get.call_args.args == (_URL,)
        assert session.get.call_args.kwargs["timeout"].total == POLL_TIMEOUT_S


def _status_error(
    error: type[openai.APIStatusError], status: int
) -> openai.APIStatusError:
    response = httpx.Response(status, request=_REQUEST)
    return error("nope", response=response, body=None)


def _cold() -> openai.InternalServerError:
    return _status_error(openai.InternalServerError, 503)


class _Warm:
    """A warm body that counts, suspends, and raises ``errors`` in order.

    It ALWAYS suspends: one that never yields lets a burst of callers run one
    at a time, which would hide a check-then-act race.
    """

    def __init__(self, *errors: Exception | None) -> None:
        self.calls = 0
        self._errors = list(errors)

    async def __call__(self) -> None:
        self.calls += 1
        await asyncio.sleep(0)
        error = self._errors.pop(0) if self._errors else None
        if error is not None:
            raise error


class _Call:
    """A call that suspends, raises ``errors`` in order, then answers."""

    def __init__(self, *errors: Exception) -> None:
        self.calls = 0
        self._errors = list(errors)

    async def __call__(self) -> str:
        self.calls += 1
        await asyncio.sleep(0)
        if self._errors:
            raise self._errors.pop(0)
        return "ok"


class TestEnsureWarm:
    async def test_a_burst_and_every_later_caller_share_one_warm(self) -> None:
        warm = _Warm()
        gate = WarmGate(warm, label="app")

        await asyncio.gather(*(gate.ensure_warm() for _ in range(8)))
        await gate.ensure_warm()

        assert warm.calls == 1

    async def test_a_failed_warm_reaches_every_waiter_and_is_retried(self) -> None:
        warm = _Warm(*[ExtractionError("gave up")] * 3)
        gate = WarmGate(warm, label="app")

        results = await asyncio.gather(
            *(gate.ensure_warm() for _ in range(3)), return_exceptions=True
        )
        assert [type(result) for result in results] == [ExtractionError] * 3

        await gate.ensure_warm()
        assert warm.calls == 4

    async def test_a_cancelled_warm_does_not_leave_the_lock_held(self) -> None:
        warm = _Warm()
        gate = WarmGate(warm, label="app")
        winner = asyncio.create_task(gate.ensure_warm())
        await asyncio.sleep(0)

        winner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await winner
        await gate.ensure_warm()

        assert warm.calls == 2


def test_the_gate_survives_a_second_event_loop() -> None:
    """An ``asyncio.Lock`` binds to one loop, and so does the HTTP pool the
    warm built, so a new loop warms again."""

    warm = _Warm()
    gate = WarmGate(warm, label="app")

    async def burst() -> None:
        await asyncio.gather(*(gate.ensure_warm() for _ in range(2)))

    for _ in range(2):
        asyncio.run(burst())

    assert warm.calls == 2


class TestCall:
    @pytest.mark.parametrize(
        "error",
        [_cold(), openai.APIConnectionError(request=_REQUEST)],
        ids=["503", "refused"],
    )
    async def test_a_cold_answer_re_warms_once_and_retries_once(
        self, error: Exception
    ) -> None:
        warm, call = _Warm(), _Call(error)

        assert await WarmGate(warm, label="app").call(call) == "ok"

        assert (warm.calls, call.calls) == (2, 2)

    async def test_concurrent_cold_callers_share_one_re_warm(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        warm = _Warm()
        gate = WarmGate(warm, label="app")
        calls = [_Call(_cold()) for _ in range(8)]
        await gate.ensure_warm()

        assert await asyncio.gather(*(gate.call(c) for c in calls)) == ["ok"] * 8

        assert warm.calls == 2
        assert sum(call.calls for call in calls) == 16
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1

    async def test_a_second_cold_answer_raises_a_retryable_error(self) -> None:
        warm, call = _Warm(), _Call(_cold(), _cold())

        with pytest.raises(ExtractionError) as exc_info:
            await WarmGate(warm, label="app").call(call)

        assert exc_info.value.status_code == 503
        assert (warm.calls, call.calls) == (2, 2)

    @pytest.mark.parametrize("cold_first", [False, True])
    async def test_a_timeout_is_a_slow_server_not_a_cold_one(
        self, cold_first: bool
    ) -> None:
        """``APITimeoutError`` IS an ``APIConnectionError``, but a cold server
        answers 503 at once, so re-sending a slow call only doubles the wait."""

        timeout = openai.APITimeoutError(request=_REQUEST)
        warm = _Warm()
        call = _Call(*[_cold()] * cold_first, timeout)

        with pytest.raises(openai.APITimeoutError) as exc_info:
            await WarmGate(warm, label="app").call(call)

        assert exc_info.value is timeout
        assert warm.calls == call.calls == 1 + cold_first

    @pytest.mark.parametrize(
        "failure",
        [ExtractionError("gave up", status_code=503), ModelError("HTTP 403")],
        ids=["retryable", "configuration"],
    )
    async def test_a_failed_re_warm_keeps_its_type_and_status(
        self, failure: ModelError
    ) -> None:
        call = _Call(_cold())

        with pytest.raises(ModelError, match=str(failure)) as exc_info:
            await WarmGate(_Warm(None, failure), label="app").call(call)

        assert type(exc_info.value) is type(failure)
        expected: Any = getattr(failure, "status_code", None)
        assert getattr(exc_info.value, "status_code", None) == expected
        assert call.calls == 1

    @pytest.mark.parametrize(
        "error",
        [
            _status_error(openai.RateLimitError, 429),
            _status_error(openai.BadRequestError, 400),
            ValueError("bad payload"),
        ],
        ids=["429", "400", "not-an-sdk-error"],
    )
    async def test_anything_else_passes_through_without_a_re_warm(
        self, error: Exception
    ) -> None:
        warm, call = _Warm(), _Call(error)

        with pytest.raises(type(error)) as exc_info:
            await WarmGate(warm, label="app").call(call)

        assert exc_info.value is error
        assert (warm.calls, call.calls) == (1, 1)
