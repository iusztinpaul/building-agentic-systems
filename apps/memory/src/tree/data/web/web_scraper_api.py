"""HTTP client for Bright Data Web Scraper API dataset collections."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from tree.config.settings import settings
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)

logger = logging.getLogger(__name__)

_BRIGHTDATA_TRIGGER_URL = "https://api.brightdata.com/datasets/v3/trigger"
_BRIGHTDATA_PROGRESS_URL = "https://api.brightdata.com/datasets/v3/progress"
_BRIGHTDATA_SNAPSHOT_URL = "https://api.brightdata.com/datasets/v3/snapshot"

_HTTP_REQUEST_TIMEOUT_SECONDS = 60.0

_MAX_ERROR_BODY_CHARS = 500

_READY_STATUS = "ready"
_FAILED_STATUS = "failed"


class BrightDataTimeoutError(Exception):
    """Raised when a collection is not ready within the bounded wait."""


async def collect(
    dataset_id: str,
    inputs: list[dict[str, Any]],
    *,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> list[dict[str, Any]]:
    """Run one Bright Data dataset collection and return its records.

    The synchronous ``/scrape`` endpoint is not used because it waits for one minute
    only. A measured collection of a single video took about 173 s.

    Args:
        dataset_id: Bright Data scraper identifier, such as ``gd_...``.
        inputs: Collection input rows, such as ``[{"url": "https://..."}]``. An
            empty list needs no credentials and makes no request.
        timeout_seconds: Upper bound on the poll wait, measured from the moment the
            trigger returns.

    Raises:
        BrightDataConfigurationError: If the API key is empty.
        BrightDataRequestError: On a rejected request, an unusable response, a
            failed collection, or a transport failure.
        BrightDataTimeoutError: If the snapshot is not ready in time.
    """

    if not inputs:
        logger.info("No inputs for dataset %s; skipping collection", dataset_id)
        return []

    api_key = _resolve_api_key()

    snapshot_id = await _trigger(dataset_id, inputs, api_key=api_key)
    await _wait_until_ready(
        snapshot_id,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )
    records = await _download_snapshot(snapshot_id, api_key=api_key)

    logger.info(
        "Bright Data snapshot %s returned %d record(s)", snapshot_id, len(records)
    )

    return records


def _resolve_api_key() -> str:
    api_key = settings.brightdata_api_key.get_secret_value()
    if not api_key:
        raise BrightDataConfigurationError("BRIGHTDATA_API_KEY is not set")

    return api_key


def _auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


async def _trigger(
    dataset_id: str, inputs: list[dict[str, Any]], *, api_key: str
) -> str:
    """Start a collection and return its ``snapshot_id``."""

    logger.info(
        "Triggering Bright Data collection on dataset %s for %d input(s)",
        dataset_id,
        len(inputs),
    )

    payload = await _post_json(
        _BRIGHTDATA_TRIGGER_URL,
        params={"dataset_id": dataset_id, "format": "json"},
        payload={"input": inputs},
        api_key=api_key,
    )

    snapshot_id = payload.get("snapshot_id") if isinstance(payload, dict) else None
    if not snapshot_id:
        raise BrightDataRequestError(
            f"Bright Data trigger response has no snapshot_id: {payload}"
        )

    logger.info("Bright Data collection triggered: snapshot %s", snapshot_id)

    return str(snapshot_id)


async def _wait_until_ready(
    snapshot_id: str,
    *,
    api_key: str,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds

    while True:
        payload = await _get_json(
            f"{_BRIGHTDATA_PROGRESS_URL}/{snapshot_id}",
            params=None,
            api_key=api_key,
        )
        status = payload.get("status") if isinstance(payload, dict) else None

        if status == _READY_STATUS:
            return

        if status == _FAILED_STATUS:
            raise BrightDataRequestError(
                f"Bright Data collection {snapshot_id} failed: {payload}"
            )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BrightDataTimeoutError(
                f"Bright Data snapshot {snapshot_id} still {status!r} after "
                f"{timeout_seconds}s"
            )

        logger.debug(
            "Bright Data snapshot %s is %r; polling again in %ss",
            snapshot_id,
            status,
            poll_interval_seconds,
        )
        await asyncio.sleep(min(poll_interval_seconds, remaining))


async def _download_snapshot(snapshot_id: str, *, api_key: str) -> list[dict[str, Any]]:
    records = await _get_json(
        f"{_BRIGHTDATA_SNAPSHOT_URL}/{snapshot_id}",
        params={"format": "json"},
        api_key=api_key,
    )

    if not isinstance(records, list):
        raise BrightDataRequestError(
            f"Bright Data snapshot {snapshot_id} is not a record list: {records}"
        )

    return records


async def _post_json(
    url: str,
    *,
    params: dict[str, Any] | None,
    payload: dict[str, Any],
    api_key: str,
) -> Any:
    try:
        async with httpx.AsyncClient(timeout=_HTTP_REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(
                url,
                params=params,
                json=payload,
                headers=_auth_headers(api_key),
            )
    except httpx.TransportError as exc:
        raise _transport_error(url, exc) from exc

    return _parse_json(response)


async def _get_json(
    url: str,
    *,
    params: dict[str, Any] | None,
    api_key: str,
) -> Any:
    """Return the parsed JSON body of one GET request.

    The timeout is 60 s because the ``httpx`` default of 5 s is too short for a
    snapshot download.
    """

    try:
        async with httpx.AsyncClient(timeout=_HTTP_REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(
                url,
                params=params,
                headers=_auth_headers(api_key),
            )
    except httpx.TransportError as exc:
        raise _transport_error(url, exc) from exc

    return _parse_json(response)


def _transport_error(url: str, exc: httpx.TransportError) -> BrightDataRequestError:
    """Wrap a transport failure in the error type that callers fall back on.

    A raw ``httpx`` error would skip the Gemini fallback, fail the Prefect task, and
    use up its retries. Only ``httpx.TransportError`` is wrapped, so other errors
    still surface as themselves.
    """

    return BrightDataRequestError(
        f"Bright Data Web Scraper API request to {url} failed at the transport "
        f"layer: {type(exc).__name__}: {exc}"
    )


def _parse_json(response: httpx.Response) -> Any:
    """Decode the response body, or raise ``BrightDataRequestError``.

    Bright Data can answer HTTP 200 with a captcha or rate-limit HTML page, or with
    an empty body. ``ValueError`` covers a body that is not JSON and a body that is
    not text.
    """

    if response.status_code < 200 or response.status_code >= 300:
        raise BrightDataRequestError(
            f"Bright Data Web Scraper API returned HTTP {response.status_code} "
            f"for {response.request.url}: {_body_excerpt(response)}"
        )

    try:
        return response.json()
    except ValueError as exc:
        raise BrightDataRequestError(
            f"Bright Data Web Scraper API returned HTTP {response.status_code} "
            f"with a non-JSON body for {response.request.url}: "
            f"{_body_excerpt(response)}"
        ) from exc


def _body_excerpt(response: httpx.Response) -> str:
    """Return the response body, truncated so that an HTML captcha page does not flood
    the logs.
    """

    body = response.text
    if len(body) <= _MAX_ERROR_BODY_CHARS:
        return body

    return f"{body[:_MAX_ERROR_BODY_CHARS]}… ({len(body)} chars, truncated)"
