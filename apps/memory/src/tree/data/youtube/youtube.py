"""YouTube helpers that parse URLs, fetch metadata, and build and load documents."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import feedparser
import httpx
from beanie import PydanticObjectId

from tree.data.youtube.types import FetchedTranscript, VideoMetadata
from tree.data.persist import insert_or_upgrade_latent
from tree.entities.documents import Document, SourceType

logger = logging.getLogger(__name__)

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

_VIDEO_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
}

_RSS_HOSTS = {
    "youtube.com",
    "www.youtube.com",
}

_FEED_TIMEOUT_SECONDS = 30.0

_OEMBED_ENDPOINT = "https://www.youtube.com/oembed"
_OEMBED_TIMEOUT_SECONDS = 30.0
_SUMMARY_MAX_CHARS = 280

INVALID_URL_ERROR = "invalid_url: no video id in input"


def _normalize_host(host: str | None) -> str:
    return (host or "").lower()


def extract_video_id(url_or_id: str) -> str | None:
    """Return the 11-character video id from a bare id or a YouTube URL.

    Supported URLs are ``youtu.be/<id>``, ``/watch?v=<id>``, ``/shorts/<id>`` and
    ``/embed/<id>``.
    """

    if not url_or_id:
        return None

    if _VIDEO_ID_RE.match(url_or_id):
        return url_or_id

    parsed = urlparse(url_or_id)
    host = _normalize_host(parsed.hostname)
    if host not in _VIDEO_HOSTS:
        return None

    if host == "youtu.be":
        candidate = parsed.path.lstrip("/").split("/", 1)[0]
        return candidate if _VIDEO_ID_RE.match(candidate) else None

    if parsed.path == "/watch":
        values = parse_qs(parsed.query).get("v", [])
        if values and _VIDEO_ID_RE.match(values[0]):
            return values[0]
        return None

    if parsed.path.startswith("/shorts/"):
        candidate = parsed.path[len("/shorts/") :].split("/", 1)[0]
        return candidate if _VIDEO_ID_RE.match(candidate) else None

    if parsed.path.startswith("/embed/"):
        candidate = parsed.path[len("/embed/") :].split("/", 1)[0]
        return candidate if _VIDEO_ID_RE.match(candidate) else None

    return None


def extract_channel_id_from_rss_url(url: str) -> str | None:
    """Return the channel id, or ``None`` when ``url`` is not a YouTube channel feed."""

    if not url:
        return None

    parsed = urlparse(url)
    if _normalize_host(parsed.hostname) not in _RSS_HOSTS:
        return None
    if parsed.path != "/feeds/videos.xml":
        return None

    values = parse_qs(parsed.query).get("channel_id", [])
    if not values or not values[0]:
        return None
    return values[0]


def canonical_video_url(video_id: str) -> str:
    """Return the one URL form used as ``Document.source_uri``, so that every URL shape
    of a video deduplicates to one document.
    """

    return f"https://www.youtube.com/watch?v={video_id}"


async def fetch_feed(feed_url: str) -> list[dict]:
    """Return the raw entries of a YouTube channel Atom feed.

    A malformed feed that still has entries is accepted.
    """

    logger.info("Fetching RSS feed: %s", feed_url)

    async with httpx.AsyncClient() as client:
        response = await client.get(
            feed_url, follow_redirects=True, timeout=_FEED_TIMEOUT_SECONDS
        )
        response.raise_for_status()

    feed = feedparser.parse(response.text)
    if feed.bozo and not feed.entries:
        raise ValueError(
            f"Failed to parse RSS feed from {feed_url}: {feed.bozo_exception}"
        )

    return list(feed.entries)


def extract_video_url(entry: dict) -> str | None:
    """Return the canonical video URL of a feed entry, or ``None`` when it has no video
    id.
    """

    if not entry:
        return None

    raw_id = entry.get("yt_videoid")
    if raw_id:
        video_id = extract_video_id(raw_id)
        if video_id is not None:
            return canonical_video_url(video_id)

    link = entry.get("link")
    if link:
        video_id = extract_video_id(link)
        if video_id is not None:
            return canonical_video_url(video_id)

    return None


def _parse_published(entry: dict) -> datetime | None:
    """Return the publish date in UTC, or ``None`` when it is missing or unparseable.

    YouTube feeds use ISO-8601. RFC-2822 is accepted as a fallback.
    """

    published = entry.get("published")
    if not published:
        return None

    try:
        dt = datetime.fromisoformat(published)
    except ValueError, TypeError:
        try:
            dt = parsedate_to_datetime(published)
        except ValueError, TypeError:
            return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt


def feed_entry_to_metadata(entry: dict) -> VideoMetadata:
    """Map a feed entry to ``VideoMetadata``. The feed has no duration.

    Raises:
        ValueError: If the entry has no video id.
    """

    raw_id = entry.get("yt_videoid")
    video_id: str | None
    if raw_id:
        video_id = extract_video_id(raw_id)
    else:
        video_id = extract_video_id(entry.get("link", ""))
    if video_id is None:
        raise ValueError("Atom entry has no resolvable video id")

    title = entry.get("title") or None
    channel = entry.get("author") or None
    channel_id = entry.get("yt_channelid") or None
    publish_date = _parse_published(entry)

    return VideoMetadata(
        video_id=video_id,
        title=title,
        channel=channel,
        channel_id=channel_id,
        publish_date=publish_date,
    )


async def fetch_oembed_metadata(video_url: str) -> dict[str, Any]:
    """Return the oEmbed payload of a video, or ``{}`` when YouTube answers 404.

    Other HTTP errors propagate so that Prefect can retry.
    """

    logger.info("Fetching oEmbed metadata: %s", video_url)

    params = {"url": video_url, "format": "json"}
    async with httpx.AsyncClient() as client:
        response = await client.get(
            _OEMBED_ENDPOINT,
            params=params,
            follow_redirects=True,
            timeout=_OEMBED_TIMEOUT_SECONDS,
        )

    if response.status_code == 404:
        logger.debug(
            "oEmbed returned 404 for %s — proceeding with no metadata", video_url
        )
        return {}

    response.raise_for_status()
    return response.json()


def parse_oembed_metadata(payload: dict[str, Any], *, video_id: str) -> VideoMetadata:
    """Map an oEmbed payload to ``VideoMetadata``.

    oEmbed has no publish date and no duration.
    """

    title = payload.get("title") or None
    channel = payload.get("author_name") or None

    return VideoMetadata(
        video_id=video_id,
        title=title,
        channel=channel,
    )


def build_document(
    *,
    video_id: str,
    metadata: VideoMetadata,
    transcript: FetchedTranscript,
    user_id: PydanticObjectId,
) -> Document:
    """Build a ``Document`` whose content is the transcript.

    ``date`` is the current time when the publish date is unknown.
    """

    title = metadata.title or f"YouTube video {video_id}"
    summary = metadata.title or transcript.plain_text[:_SUMMARY_MAX_CHARS]
    authors = [metadata.channel] if metadata.channel else []
    date = metadata.publish_date or datetime.now(tz=timezone.utc)

    return Document(
        source_type=SourceType.YOUTUBE,
        source_uri=canonical_video_url(video_id),
        user_id=user_id,
        title=title,
        summary=summary,
        content=transcript.plain_text,
        authors=authors,
        date=date,
    )


def build_failure_document(
    *,
    source_uri: str,
    metadata: VideoMetadata | None,
    ingest_error: str,
    user_id: PydanticObjectId,
) -> Document:
    """Build the row that records a failed ingest.

    The extraction pipelines skip it because ``content`` is ``None``. ``source_uri``
    is the canonical URL, so that a later success replaces the row. It is the raw
    input when no video id was found. ``ingest_error`` has the form
    ``<code>: <message>``.
    """

    return Document(
        source_type=SourceType.YOUTUBE,
        source_uri=source_uri,
        user_id=user_id,
        title=metadata.title if metadata else None,
        content=None,
        authors=[metadata.channel] if metadata and metadata.channel else [],
        date=metadata.publish_date if metadata else None,
        ingest_error=ingest_error,
    )


async def load_video_document(doc: Document) -> Document | None:
    """Persist ``doc``, or return ``None`` when the video is already ingested.

    A ``LATENT`` placeholder and a failure row are replaced. A failed video is tried
    again on every run without a limit, so each attempt logs a warning.
    """

    existing = await Document.find_one(
        {"user_id": doc.user_id, "source_uri": doc.source_uri}
    )
    if (
        existing
        and existing.source_type != SourceType.LATENT
        and existing.ingest_error is None
    ):
        logger.debug("Skipping duplicate: %s", doc.source_uri)
        return None

    if existing:
        if existing.ingest_error is not None:
            logger.warning(
                "Re-attempting previously failed ingest: %s (prior error: %s)",
                doc.source_uri,
                existing.ingest_error,
            )
            outcome = "Replaced errored document"
        else:
            outcome = "Upgraded latent document"
        doc.id = existing.id
        await doc.replace()
        logger.info("%s: %s", outcome, doc.source_uri)
    else:
        if await insert_or_upgrade_latent(doc) is None:
            return None
        if doc.ingest_error is not None:
            logger.info(
                "Recorded ingest failure: %s (%s)", doc.source_uri, doc.ingest_error
            )
        else:
            logger.info("Ingested: %s", doc.source_uri)

    return doc
