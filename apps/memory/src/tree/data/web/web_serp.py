"""HTTP client for Bing searches through the Bright Data SERP API."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import math
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel, Field

from tree.config.settings import settings
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)

logger = logging.getLogger(__name__)


class SearchResult(BaseModel):
    """One organic search result."""

    rank: int = Field(
        ..., description="Position within the organic results, 1-indexed."
    )
    title: str
    url: str
    snippet: str = Field(
        default="", description="Description / page summary; may be empty."
    )


_BRIGHTDATA_REQUEST_URL = "https://api.brightdata.com/request"
_PAGE_SIZE = 10
_QUERY_LOG_MAX_CHARS = 100
_SNIPPET_MAX_CHARS = 300
_BODY_PREVIEW_MAX_CHARS = 200
_EXTRA_PAGES = 2
_MAX_CONSECUTIVE_NO_NEW_PAGES = 2
_DEFAULT_TIMEOUT_SECONDS = 60.0

_NO_RESULTS_INDICATORS = (
    "there are no results for",
    "no results found",
    "did not match any",
)

_BING_HOST = "bing.com"
_CHROME_EXACT_HOSTS = ("microsoft.com",)

_BING_REDIRECT_PATH = "/ck/a"
_BING_REDIRECT_TOKEN_PREFIX = "a1"

_TRACKING_QUERY_PARAMS = frozenset({"msockid"})

_COOLDOWN_MARKER = "This query recently failed and cannot be attempted at this time"
_COOLDOWN_RETRY_SECONDS = 15.0
_COOLDOWN_SCAN_CHARS = 300


class BrightDataCooldownError(BrightDataRequestError):
    """Raised when Bright Data answers with its cooldown sentence twice for one page.

    The message is Bright Data's own sentence. The search can be retried after 15 s
    or more.
    """


def _resolve_credentials() -> tuple[str, str]:
    api_key = settings.brightdata_api_key.get_secret_value()
    if not api_key:
        raise BrightDataConfigurationError("BRIGHTDATA_API_KEY is not set")

    zone = settings.brightdata_serp_zone
    if not zone:
        raise BrightDataConfigurationError("BRIGHTDATA_SERP_ZONE is not set")

    return api_key, zone


def _build_serp_url(
    *,
    query: str,
    country: str | None,
    language: str | None,
    offset: int,
) -> str:
    """Return the Bing search URL for one page of results.

    ``offset`` is 0-indexed. Bing's ``first`` parameter is 1-indexed.
    """

    params: list[tuple[str, str]] = [("q", query)]
    if country:
        params.append(("cc", country))
    if language:
        params.append(("setLang", language))
    params.append(("first", str(offset + 1)))
    return f"https://www.bing.com/search?{urlencode(params)}"


def _is_chrome_host(host: str) -> bool:
    """Return whether ``host`` serves Bing's own links, such as ads and verticals.

    Only the apex ``microsoft.com`` counts. Pages on ``learn.microsoft.com`` are
    legitimate results.
    """

    return (
        host == _BING_HOST
        or host.endswith("." + _BING_HOST)
        or host in _CHROME_EXACT_HOSTS
    )


def _decode_bing_redirect(href: str) -> str | None:
    """Return the target of a ``bing.com/ck/a?...&u=a1<base64url>`` redirect.

    Bing strips the base64 padding, so it is restored before decoding.
    """

    tokens = parse_qs(urlparse(href).query).get("u")
    if not tokens or not tokens[0].startswith(_BING_REDIRECT_TOKEN_PREFIX):
        return None

    token = tokens[0][len(_BING_REDIRECT_TOKEN_PREFIX) :]
    token += "=" * (-len(token) % 4)
    try:
        decoded = base64.urlsafe_b64decode(token).decode("utf-8")
    except binascii.Error, UnicodeDecodeError, ValueError:
        return None

    return decoded if decoded.startswith(("http://", "https://")) else None


def _strip_tracking_params(url: str) -> str:
    """Drop the ``msockid`` session id that Bing appends to direct links.

    It would defeat URL deduplication and end up in the ingested source URLs.
    """

    parsed = urlparse(url)
    if not parsed.query:
        return url

    params = parse_qsl(parsed.query, keep_blank_values=True)
    kept = [(key, value) for key, value in params if key not in _TRACKING_QUERY_PARAMS]
    if len(kept) == len(params):
        return url

    return urlunparse(parsed._replace(query=urlencode(kept)))


def _resolve_bing_href(href: str) -> str | None:
    """Return the real destination of a Bing result link.

    Returns ``None`` for a link that is not an organic result, such as an ad or a
    relative link to a Bing vertical.
    """

    if not href.startswith(("http://", "https://")):
        return None

    parsed = urlparse(href)
    host = (parsed.hostname or "").lower()

    if not _is_chrome_host(host):
        return _strip_tracking_params(href)

    if parsed.path == _BING_REDIRECT_PATH:
        decoded = _decode_bing_redirect(href)
        return _strip_tracking_params(decoded) if decoded is not None else None

    return None


def _clean_snippet(text: str) -> str:
    text = " ".join(text.split())
    if len(text) > _SNIPPET_MAX_CHARS:
        text = text[:_SNIPPET_MAX_CHARS].rstrip() + "..."
    return text


def _extract_snippet(result: Tag, title: str) -> str:
    """Return the best available snippet for one ``li.b_algo`` element.

    The classic layout puts the snippet in ``.b_caption p``. The image-caption
    layout leaves ``.b_caption`` empty and puts the ``p`` beside the title. The last
    resort is the element's own text without the title.
    """

    paragraph = result.select_one(".b_caption p") or result.select_one("p")
    if paragraph is not None:
        text = paragraph.get_text(" ", strip=True)
        if text:
            return _clean_snippet(text)

    text = result.get_text(" ", strip=True)
    if title and text.startswith(title):
        text = text[len(title) :].lstrip()
    return _clean_snippet(text)


def _parse_serp_html(
    html: str,
    *,
    starting_rank: int,
    seen_urls: set[str],
) -> tuple[list[SearchResult], int]:
    """Return the new organic results of one page and the number of duplicates dropped.

    Links outside ``li.b_algo`` are top answers and ads. ``seen_urls`` is shared by
    the pages of one search and is updated in place.
    """

    soup = BeautifulSoup(html, "html.parser")

    results: list[SearchResult] = []
    duplicates = 0
    next_rank = starting_rank

    for result in soup.select("li.b_algo"):
        anchor = result.select_one("h2 > a")
        if anchor is None:
            continue

        url = _resolve_bing_href(str(anchor.get("href") or ""))
        if url is None:
            continue
        if url in seen_urls:
            duplicates += 1
            continue

        title = anchor.get_text(strip=True)
        if not title:
            continue
        seen_urls.add(url)

        results.append(
            SearchResult(
                rank=next_rank,
                title=title,
                url=url,
                snippet=_extract_snippet(result, title),
            )
        )
        next_rank += 1

    return results, duplicates


def _is_cooldown_body(text: str) -> bool:
    """Return whether ``text`` is the cooldown sentence that Bright Data sends with a
    2xx status.

    Only the start of the body is checked, because a real results page can quote the
    sentence.
    """

    head = text[:_COOLDOWN_SCAN_CHARS].lower()
    return _COOLDOWN_MARKER.lower() in head


def _looks_like_legitimate_empty_serp(body: str) -> bool:
    """Return whether ``body`` is a real results page that reports no results.

    Bing writes "There are no results for ...". The other indicators are generic.
    """

    if not body:
        return False

    lowered = body.lower()
    return any(indicator in lowered for indicator in _NO_RESULTS_INDICATORS)


def _parse_organic_or_warn(
    body: str,
    *,
    status: int,
    content_type: str,
    starting_rank: int,
    seen_urls: set[str],
    query_for_log: str,
) -> list[SearchResult]:
    """Return the new organic results of one page, and log why when there are none.

    A page that is neither a repeat nor a real empty results page logs a warning,
    because its shape is unexpected.
    """

    parsed, duplicates = _parse_serp_html(
        body, starting_rank=starting_rank, seen_urls=seen_urls
    )
    if parsed:
        return parsed

    if duplicates:
        logger.info(
            "SERP page added no new results — all %d already seen (query=%s)",
            duplicates,
            query_for_log,
        )
        return []

    if _looks_like_legitimate_empty_serp(body):
        logger.info(
            "SERP returned 0 organic results for query (query=%s)",
            query_for_log,
        )
        return []

    body_preview = body[:_BODY_PREVIEW_MAX_CHARS]
    logger.warning(
        "SERP response had unexpected shape; returning [] "
        "(status=%d, content_type=%s, body_preview=%s)",
        status,
        content_type,
        body_preview,
    )
    return []


async def _post_serp_page(
    client: httpx.AsyncClient,
    *,
    payload: dict[str, str],
    headers: dict[str, str],
) -> httpx.Response:
    response = await client.post(
        _BRIGHTDATA_REQUEST_URL,
        json=payload,
        headers=headers,
    )

    if response.status_code < 200 or response.status_code >= 300:
        raise BrightDataRequestError(
            f"Bright Data SERP API returned HTTP {response.status_code}: "
            f"{response.text}"
        )

    return response


async def _fetch_serp_page(
    client: httpx.AsyncClient,
    *,
    payload: dict[str, str],
    headers: dict[str, str],
    query_for_log: str,
    offset: int,
) -> httpx.Response:
    """Fetch one results page, and wait out one cooldown answer."""

    response = await _post_serp_page(client, payload=payload, headers=headers)
    if not _is_cooldown_body(response.text):
        return response

    logger.warning(
        "SERP cooldown for query=%s — retrying once in %.1fs (offset=%d)",
        query_for_log,
        _COOLDOWN_RETRY_SECONDS,
        offset,
    )
    await asyncio.sleep(_COOLDOWN_RETRY_SECONDS)

    response = await _post_serp_page(client, payload=payload, headers=headers)
    if _is_cooldown_body(response.text):
        raise BrightDataCooldownError(response.text.strip()[:_COOLDOWN_SCAN_CHARS])

    return response


async def search(
    query: str,
    *,
    num_results: int = 10,
    country: str | None = None,
    language: str | None = None,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
) -> list[SearchResult]:
    """Run a Bing query and return up to ``num_results`` organic results, unique by URL.

    Google is not used because it wraps every organic link in an encrypted ``/goto``
    redirect that Bright Data does not resolve. The page is requested as HTML because
    the project's SERP zone returns no organic results with ``brd_json=1``.

    Bing serves 5 to 10 organic results per page, so a short page does not end the
    search. Bing sometimes serves page 1 again, so only a second page in a row
    without a new URL ends it. The offset grows by 10 per page because Bing counts
    result slots, and rich blocks also fill slots.

    When a later page times out, cannot connect, or stays in cooldown, the results
    collected so far are returned.

    Args:
        country: 2-letter ISO country code.
        language: Language code, such as ``en`` or ``en-US``.
        timeout_seconds: Timeout per request. Live answers took up to 48 s, so 30 s
            is too short.

    Raises:
        BrightDataConfigurationError: If the API key or the SERP zone is empty.
        BrightDataCooldownError: If the first page stays in cooldown.
        BrightDataRequestError: On any non-2xx response.
        httpx.TimeoutException, httpx.ConnectError: If the first page times out or
            cannot connect.
        ValueError: If ``query`` is blank or ``num_results`` is below 1.
    """

    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must not be empty")

    if num_results < 1:
        raise ValueError("num_results must be >= 1")

    api_key, zone = _resolve_credentials()

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    truncated_query = (
        query
        if len(query) <= _QUERY_LOG_MAX_CHARS
        else query[:_QUERY_LOG_MAX_CHARS] + "..."
    )
    logger.info("Running Bing SERP query via Bright Data (query=%s)", truncated_query)

    aggregated: list[SearchResult] = []
    seen_urls: set[str] = set()
    consecutive_no_new_pages = 0
    max_pages = math.ceil(num_results / _PAGE_SIZE) + _EXTRA_PAGES

    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        for page_index in range(max_pages):
            if len(aggregated) >= num_results:
                break

            offset = page_index * _PAGE_SIZE
            serp_url = _build_serp_url(
                query=query,
                country=country,
                language=language,
                offset=offset,
            )
            payload = {
                "zone": zone,
                "url": serp_url,
                "format": "raw",
                "data_format": "html",
            }

            try:
                response = await _fetch_serp_page(
                    client,
                    payload=payload,
                    headers=headers,
                    query_for_log=truncated_query,
                    offset=offset,
                )
            except (
                BrightDataCooldownError,
                httpx.TimeoutException,
                httpx.ConnectError,
            ) as exc:
                if not aggregated:
                    raise
                logger.warning(
                    "SERP page failed for query=%s at offset=%d (%s) — "
                    "returning the %d result(s) already collected",
                    truncated_query,
                    offset,
                    type(exc).__name__,
                    len(aggregated),
                )
                break

            page_results = _parse_organic_or_warn(
                response.text,
                status=response.status_code,
                content_type=response.headers.get("content-type", ""),
                starting_rank=len(aggregated) + 1,
                seen_urls=seen_urls,
                query_for_log=truncated_query,
            )
            if page_results:
                consecutive_no_new_pages = 0
                aggregated.extend(page_results)
                continue

            consecutive_no_new_pages += 1
            if (
                _looks_like_legitimate_empty_serp(response.text)
                or consecutive_no_new_pages >= _MAX_CONSECUTIVE_NO_NEW_PAGES
            ):
                break

    return aggregated[:num_results]
