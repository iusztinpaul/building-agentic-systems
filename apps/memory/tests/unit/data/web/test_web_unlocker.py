import json
from functools import partial
from types import SimpleNamespace
from typing import Literal

import httpx
import pytest
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
    fetch_url,
)


def _serve(
    mocker: MockerFixture,
    response: httpx.Response,
    *,
    api_key: str = "my-key",
    zone: str = "my-zone",
) -> list[httpx.Request]:
    """Answer every Bright Data request with ``response``; return the requests made."""

    requests: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return response

    mocker.patch(
        "tree.data.web.web_unlocker.settings",
        SimpleNamespace(
            brightdata_api_key=SecretStr(api_key), brightdata_unlocker_zone=zone
        ),
    )
    mocker.patch(
        "tree.data.web.web_unlocker.httpx.AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(_handle)),
    )
    return requests


@pytest.mark.parametrize("data_format", ["markdown", "html"])
async def test_returns_the_body_verbatim_from_an_authenticated_request(
    mocker: MockerFixture, data_format: Literal["markdown", "html"]
) -> None:
    requests = _serve(mocker, httpx.Response(200, text="# Heading\n\n<b>body</b> "))

    result = await fetch_url("https://example.com/article", data_format=data_format)

    assert result == "# Heading\n\n<b>body</b> "
    [request] = requests
    assert str(request.url) == "https://api.brightdata.com/request"
    assert request.headers["Authorization"] == "Bearer my-key"
    assert json.loads(request.content) == {
        "zone": "my-zone",
        "url": "https://example.com/article",
        "format": "raw",
        "data_format": data_format,
    }


@pytest.mark.parametrize("status_code", [302, 403, 500])
async def test_a_non_2xx_answer_raises_with_its_status(
    mocker: MockerFixture, status_code: int
) -> None:
    _serve(mocker, httpx.Response(status_code, text="boom"))

    with pytest.raises(BrightDataRequestError, match=f"{status_code}.*boom"):
        await fetch_url("https://example.com")


@pytest.mark.parametrize(
    ("api_key", "zone", "missing"),
    [("", "z", "BRIGHTDATA_API_KEY"), ("k", "", "BRIGHTDATA_UNLOCKER_ZONE")],
)
async def test_missing_credentials_raise_before_any_request(
    mocker: MockerFixture, api_key: str, zone: str, missing: str
) -> None:
    requests = _serve(mocker, httpx.Response(200), api_key=api_key, zone=zone)

    with pytest.raises(BrightDataConfigurationError, match=missing):
        await fetch_url("https://example.com")

    assert requests == []


@pytest.mark.parametrize(
    "url", ["", "   ", "example.com", "ftp://example.com", "javascript:void(0)"]
)
async def test_a_non_web_url_raises_before_any_request(
    mocker: MockerFixture, url: str
) -> None:
    requests = _serve(mocker, httpx.Response(200))

    with pytest.raises(ValueError, match="http"):
        await fetch_url(url)

    assert requests == []
