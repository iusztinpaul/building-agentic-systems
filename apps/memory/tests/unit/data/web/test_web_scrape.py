"""Unit tests for ``tree.data.web.web_scrape.scrape_one``.

``fetch_url`` is mocked: these tests pin the envelope ``scrape_one`` returns —
truncation on success, and the ``error_type`` each failure mode maps to.
"""

from __future__ import annotations

import httpx
import pytest

from tree.data.web import web_scrape
from tree.data.web.web_scrape import scrape_one
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)

_URL = "https://example.com/page"


def _patch_fetch(mocker, **kwargs: object):
    return mocker.patch.object(web_scrape, "fetch_url", mocker.AsyncMock(**kwargs))


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.brightdata.com/request")
    response = httpx.Response(status_code=status_code, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


class TestScrapeOneSuccess:
    async def test_returns_the_full_content_and_forwards_the_request(
        self, mocker
    ) -> None:
        fetch = _patch_fetch(mocker, return_value="# Title\nBody")

        result = await scrape_one(
            _URL, data_format="markdown", max_chars=None, timeout_seconds=12.5
        )

        fetch.assert_awaited_once_with(
            _URL, data_format="markdown", timeout_seconds=12.5
        )
        assert result == {
            "url": _URL,
            "data_format": "markdown",
            "success": True,
            "content": "# Title\nBody",
            "length": 12,
            "truncated": False,
            "error": None,
            "error_type": None,
        }

    async def test_content_longer_than_max_chars_is_truncated(self, mocker) -> None:
        _patch_fetch(mocker, return_value="abcdefghij")

        result = await scrape_one(
            _URL, data_format="html", max_chars=4, timeout_seconds=5
        )

        assert (result["content"], result["length"], result["truncated"]) == (
            "abcd",
            10,
            True,
        )

    async def test_content_exactly_max_chars_is_not_truncated(self, mocker) -> None:
        _patch_fetch(mocker, return_value="abcd")

        result = await scrape_one(
            _URL, data_format="html", max_chars=4, timeout_seconds=5
        )

        assert (result["content"], result["length"], result["truncated"]) == (
            "abcd",
            4,
            False,
        )


class TestScrapeOneErrorMapping:
    @pytest.mark.parametrize(
        ("error", "error_type"),
        [
            (ValueError("bad url"), "invalid_input"),
            (BrightDataConfigurationError("no key"), "configuration_error"),
            (BrightDataRequestError("rejected"), "fetch_failed"),
            (_http_status_error(502), "http_error"),
            (httpx.ConnectError("refused"), "network_error"),
            (httpx.ReadTimeout("slow"), "network_error"),
        ],
        ids=[
            "value-error",
            "configuration",
            "request",
            "http-status",
            "connect",
            "timeout",
        ],
    )
    async def test_each_failure_maps_to_its_error_type(
        self, mocker, error: Exception, error_type: str
    ) -> None:
        _patch_fetch(mocker, side_effect=error)

        result = await scrape_one(
            _URL, data_format="markdown", max_chars=100, timeout_seconds=5
        )

        assert result["error_type"] == error_type
        assert result["success"] is False
        assert (result["content"], result["length"], result["truncated"]) == (
            None,
            None,
            None,
        )
        assert (result["url"], result["data_format"]) == (_URL, "markdown")

    async def test_http_error_names_the_status_code(self, mocker) -> None:
        _patch_fetch(mocker, side_effect=_http_status_error(429))

        result = await scrape_one(
            _URL, data_format="markdown", max_chars=None, timeout_seconds=5
        )

        assert result["error"] == "HTTP 429 from Bright Data Web Unlocker"
