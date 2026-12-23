"""HTTP client for the Bright Data Web Unlocker."""

from __future__ import annotations

import logging
from typing import Literal

import httpx

from tree.config.settings import settings

logger = logging.getLogger(__name__)

_BRIGHTDATA_REQUEST_URL = "https://api.brightdata.com/request"


class BrightDataConfigurationError(Exception):
    """Raised when required Bright Data credentials are missing."""


class BrightDataRequestError(Exception):
    """Raised when Bright Data cannot be reached, or answers with an error or an
    unusable response.
    """


def _validate_url(url: str) -> None:
    """Reject URLs that Bright Data would either bill or refuse."""

    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL must start with http:// or https://")

    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("URL must start with http:// or https://")


def _resolve_credentials() -> tuple[str, str]:
    api_key = settings.brightdata_api_key.get_secret_value()
    if not api_key:
        raise BrightDataConfigurationError("BRIGHTDATA_API_KEY is not set")

    zone = settings.brightdata_unlocker_zone
    if not zone:
        raise BrightDataConfigurationError("BRIGHTDATA_UNLOCKER_ZONE is not set")

    return api_key, zone


async def fetch_url(
    url: str,
    *,
    data_format: Literal["markdown", "html"] = "markdown",
    timeout_seconds: float = 60.0,
) -> str:
    """Return the rendered content of ``url`` as markdown or raw HTML.

    Raises:
        BrightDataConfigurationError: If the API key or the unlocker zone is empty.
        ValueError: If ``url`` is not an ``http://`` or ``https://`` URL.
        BrightDataRequestError: On any non-2xx response.
        httpx.TransportError: On a timeout or a network failure.
    """

    _validate_url(url)
    api_key, zone = _resolve_credentials()

    payload = {
        "zone": zone,
        "url": url,
        "format": "raw",
        "data_format": data_format,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    logger.info("Fetching URL via Bright Data Web Unlocker: %s", url)

    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        response = await client.post(
            _BRIGHTDATA_REQUEST_URL,
            json=payload,
            headers=headers,
        )

    if response.status_code < 200 or response.status_code >= 300:
        raise BrightDataRequestError(
            f"Bright Data Web Unlocker returned HTTP {response.status_code}: "
            f"{response.text}"
        )

    return response.text
