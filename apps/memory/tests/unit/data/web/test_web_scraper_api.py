import json
from functools import partial
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tests.unit.conftest import patch_sleep
from tree.data.web.web_scraper_api import (
    BrightDataConfigurationError,
    BrightDataRequestError,
    BrightDataTimeoutError,
    collect,
)

_INPUTS = [{"url": "https://www.youtube.com/watch?v=abc123"}]
_TRIGGERED = httpx.Response(200, json={"snapshot_id": "sd_1"})
_RUNNING = httpx.Response(200, json={"status": "running"})
_READY = httpx.Response(200, json={"status": "ready"})


class _BrightData:
    """A scripted Bright Data API and the clock its poll loop runs on."""

    def __init__(self, mocker: MockerFixture) -> None:
        self.replies: list[httpx.Response | Exception] = []
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.settings = SimpleNamespace(brightdata_api_key=SecretStr("my-key"))
        module = "tree.data.web.web_scraper_api"
        mocker.patch(f"{module}.settings", self.settings)
        mocker.patch(
            f"{module}.httpx.AsyncClient",
            partial(httpx.AsyncClient, transport=httpx.MockTransport(self._handle)),
        )
        patch_sleep(mocker, module).side_effect = self.sleeps.append
        mocker.patch(
            f"{module}.time", SimpleNamespace(monotonic=lambda: sum(self.sleeps))
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def brightdata(mocker: MockerFixture) -> _BrightData:
    return _BrightData(mocker)


async def _collect(
    inputs: list[dict[str, Any]] = _INPUTS,
    *,
    timeout_seconds: float = 60.0,
    poll_interval_seconds: float = 3.5,
) -> list[dict[str, Any]]:
    return await collect(
        "gd_dataset",
        inputs,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )


async def test_triggers_polls_until_ready_then_downloads(
    brightdata: _BrightData,
) -> None:
    records = [{"title": "Demo"}]
    brightdata.replies = [
        _TRIGGERED,
        _RUNNING,
        _RUNNING,
        _READY,
        httpx.Response(200, json=records),
    ]

    assert await _collect() == records

    api = "https://api.brightdata.com/datasets/v3"
    assert [f"{r.method} {r.url}" for r in brightdata.requests] == [
        f"POST {api}/trigger?dataset_id=gd_dataset&format=json",
        f"GET {api}/progress/sd_1",
        f"GET {api}/progress/sd_1",
        f"GET {api}/progress/sd_1",
        f"GET {api}/snapshot/sd_1?format=json",
    ]
    assert json.loads(brightdata.requests[0].content) == {"input": _INPUTS}
    assert {r.headers["Authorization"] for r in brightdata.requests} == {
        "Bearer my-key"
    }
    assert brightdata.sleeps == [3.5, 3.5]


async def test_no_inputs_makes_no_request(brightdata: _BrightData) -> None:
    assert await _collect([]) == []

    assert brightdata.requests == []


async def test_a_missing_api_key_raises_before_any_request(
    brightdata: _BrightData,
) -> None:
    brightdata.settings.brightdata_api_key = SecretStr("")

    with pytest.raises(BrightDataConfigurationError, match="BRIGHTDATA_API_KEY"):
        await _collect()

    assert brightdata.requests == []


async def test_a_slow_collection_times_out_exactly_at_the_bound(
    brightdata: _BrightData,
) -> None:
    brightdata.replies = [_TRIGGERED, *[_RUNNING] * 10]

    with pytest.raises(BrightDataTimeoutError, match="sd_1"):
        await _collect(timeout_seconds=25.0, poll_interval_seconds=10.0)

    assert brightdata.sleeps == [10.0, 10.0, 5.0]


@pytest.mark.parametrize(
    "replies",
    [
        [httpx.Response(500, text="boom")],
        [httpx.Response(200, text="<html>captcha</html>")],
        [httpx.Response(200, text="")],
        [httpx.Response(200, json={"error": "bad dataset"})],
        [httpx.ConnectError("unreachable")],
        [httpx.RemoteProtocolError("disconnected")],
        [_TRIGGERED, httpx.Response(200, json={"status": "failed"})],
        [_TRIGGERED, httpx.ReadTimeout("unreachable")],
        [_TRIGGERED, _READY, httpx.Response(200, text="<html>limited</html>")],
        [_TRIGGERED, _READY, httpx.Response(200, json={"error": "gone"})],
    ],
    ids=[
        "trigger-non-2xx",
        "trigger-html-page",
        "trigger-empty-body",
        "trigger-without-snapshot-id",
        "trigger-unreachable",
        "trigger-disconnected",
        "collection-failed",
        "poll-timeout",
        "snapshot-html-page",
        "snapshot-not-a-list",
    ],
)
async def test_every_bright_data_outage_is_a_request_error(
    brightdata: _BrightData, replies: list[httpx.Response | Exception]
) -> None:
    """The transcript fallback chain catches ``BrightDataRequestError`` only."""

    brightdata.replies = list(replies)

    with pytest.raises(BrightDataRequestError):
        await _collect()

    assert brightdata.replies == []


async def test_the_error_names_the_status_and_bounds_the_body(
    brightdata: _BrightData,
) -> None:
    brightdata.replies = [httpx.Response(403, text="denied " + "x" * 10_000)]

    with pytest.raises(BrightDataRequestError, match="403.*denied") as error:
        await _collect()

    assert len(str(error.value)) < 1_000


async def test_a_bug_on_our_side_is_not_blamed_on_bright_data(
    brightdata: _BrightData,
) -> None:
    brightdata.replies = [httpx.InvalidURL("relative urls are not supported")]

    with pytest.raises(httpx.InvalidURL):
        await _collect()
