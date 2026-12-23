"""X posts, read through Bright Data's X posts scraper.

The Web Unlocker often answers with the login wall of a post, so a post never
goes through it.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from beanie import PydanticObjectId

from tree.config.app_config import app_config
from tree.data.web.web_scraper_api import collect
from tree.data.web.web_unlocker import BrightDataRequestError
from tree.entities.documents import Document, SourceType

logger = logging.getLogger(__name__)

_X_POSTS_DATASET_ID = "gd_lwxkxvnf1cynvib9co"
_X_HOSTS = frozenset({"x.com", "twitter.com"})
_HOST_PREFIX_RE = re.compile(r"^(www|mobile)\.")
_POST_PATH_RE = re.compile(r"^/[^/]+/status/\d+")
_WHITESPACE_RE = re.compile(r"\s+")
_TITLE_MAX_CHARS = 100
_SUMMARY_MAX_CHARS = 300


def is_x_post(url: str) -> bool:
    parsed = urlparse(url)
    host = _HOST_PREFIX_RE.sub("", (parsed.hostname or "").lower())
    return host in _X_HOSTS and _POST_PATH_RE.match(parsed.path) is not None


def _parse_date(value: Any) -> datetime:
    """Return the post date, or now when the record has no readable date."""

    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return datetime.now(tz=UTC)


def build_document(
    record: dict[str, Any], url: str, user_id: PydanticObjectId
) -> Document:
    """Map one scraper record to an unsaved ``Document``.

    Raises:
        BrightDataRequestError: If the record has no post text. A record of a
            failed input carries ``error`` in place of the post fields.
    """

    text = record.get("description")
    if not isinstance(text, str) or not text.strip():
        raise BrightDataRequestError(
            f"Bright Data returned no post text for {url}: "
            f"{record.get('error') or 'empty description'}"
        )

    text = text.strip()
    handle = record.get("user_posted")
    author = record.get("name") or handle or "Unknown"
    first_line = text.splitlines()[0].strip()

    return Document(
        source_type=SourceType.WEB,
        source_uri=url,
        user_id=user_id,
        title=first_line[:_TITLE_MAX_CHARS],
        summary=_WHITESPACE_RE.sub(" ", text)[:_SUMMARY_MAX_CHARS],
        content=text,
        authors=[author],
        date=_parse_date(record.get("date_posted")),
        metadata={
            "extraction": "brightdata_x_posts",
            "post_id": record.get("id"),
            "author_handle": handle,
        },
    )


async def fetch_x_post(url: str, user_id: PydanticObjectId) -> Document:
    """Build an unsaved ``Document`` from the post at ``url``.

    Each call is one collection of one record, which is billed.

    Raises:
        BrightDataConfigurationError: If the API key is empty.
        BrightDataRequestError: If the collection fails or returns no post text.
        BrightDataTimeoutError: If the collection is not ready in time.
    """

    records = await collect(
        _X_POSTS_DATASET_ID,
        [{"url": url}],
        timeout_seconds=app_config.x.brightdata_timeout_seconds,
        poll_interval_seconds=app_config.x.brightdata_poll_interval_seconds,
    )
    if not records:
        raise BrightDataRequestError(f"Bright Data returned no record for {url}")

    return build_document(records[0], url, user_id)
