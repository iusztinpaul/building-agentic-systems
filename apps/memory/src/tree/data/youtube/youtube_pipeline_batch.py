"""Prefect flow that ingests a mix of YouTube channel feeds and single videos."""

from __future__ import annotations

import logging
from itertools import batched

from beanie import PydanticObjectId
from prefect import flow, task

from tree.config.app_config import app_config
from tree.config.sources import (
    YouTubeRssSource,
    YouTubeVideoSource,
)
from tree.config.settings import settings
from tree.data.batch import gather_isolated
from tree.data.youtube.types import VideoMetadata
from tree.data.youtube.youtube import (
    extract_video_url,
    feed_entry_to_metadata,
    fetch_feed,
)
from tree.data.youtube.youtube_pipeline import (
    _batch_build_and_load,
    _partition_video_inputs,
    _resolve_video_item,
)
from tree.db import init_mongodb
from tree.entities.documents import Document

logger = logging.getLogger(__name__)

_ResolvedItem = tuple[str, VideoMetadata]


@task(name="fetch-youtube-rss-feed", retries=3, retry_delay_seconds=5)
async def fetch_rss_feed(feed_url: str) -> list[dict]:
    return await fetch_feed(feed_url)


def _resolve_feed_items(entries: list[dict]) -> list[_ResolvedItem]:
    """Return the canonical URL and the feed metadata of each entry.

    An entry without a video id is only logged, because it has no stable key to
    persist a failure row under.
    """

    items: list[_ResolvedItem] = []
    for entry in entries:
        video_url = extract_video_url(entry)
        if video_url is None:
            logger.warning("Skipping entry with no resolvable video id")
            continue
        items.append((video_url, feed_entry_to_metadata(entry)))
    return items


async def _resolve_feed(feed: YouTubeRssSource) -> list[_ResolvedItem]:
    """Resolve the feed's items. It lists its newest video first, so the slice keeps
    the newest videos.
    """

    return _resolve_feed_items((await fetch_rss_feed(feed.uri))[: feed.max_items])


@flow(name="ingest-youtube-batch-etl", log_prints=True, validate_parameters=False)
async def ingest_youtube_batch(
    entries: list[YouTubeRssSource | YouTubeVideoSource],
    user_id: PydanticObjectId,
) -> list[Document]:
    """Ingest feeds and single videos in chunks of ``app_config.data.batch_size``.

    Each chunk is one Bright Data collection, so a failed collection sends only its
    own chunk to Gemini. A feed or a video whose metadata cannot be fetched is
    skipped.

    Inputs without a video id go to the first chunk only, so each failure row is
    written once. A shard with only such inputs still runs one empty chunk to
    persist them.
    """

    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )

    feeds = [e for e in entries if isinstance(e, YouTubeRssSource)]
    video_urls = [e.uri for e in entries if isinstance(e, YouTubeVideoSource)]

    items: list[_ResolvedItem] = []
    invalid_inputs: list[str] = []

    if feeds:
        per_feed, failures = await gather_isolated(feeds, _resolve_feed)
        if failures:
            logger.warning("Feed resolve failed for %d/%d feeds", failures, len(feeds))
        items.extend(item for feed_items in per_feed for item in feed_items)

    if video_urls:
        resolvable, invalid_inputs = _partition_video_inputs(video_urls)
        resolved, failures = await gather_isolated(resolvable, _resolve_video_item)
        if failures:
            logger.warning(
                "oEmbed resolution failed for %d/%d URLs", failures, len(resolvable)
            )
        items.extend(resolved)

    if not items and not invalid_inputs:
        logger.info("YouTube: no resolvable items in shard")
        return []

    chunks = list(batched(items, app_config.data.batch_size)) or [()]
    ingested: list[Document] = []
    for index, chunk in enumerate(chunks):
        ingested.extend(
            await _batch_build_and_load(
                list(chunk),
                user_id,
                invalid_inputs=invalid_inputs if index == 0 else None,
            )
        )
        logger.info("YouTube chunk processed: %d ingested so far", len(ingested))

    logger.info(
        "YouTube: ingested %d items (%d feeds, %d single videos)",
        len(ingested),
        len(feeds),
        len(video_urls),
    )
    return ingested
