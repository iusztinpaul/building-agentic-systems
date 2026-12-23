"""Batch ingestion of Substack RSS feeds and single articles."""

from __future__ import annotations

import logging
from itertools import batched

from beanie import PydanticObjectId
from prefect import flow, task

from tree.config.app_config import app_config
from tree.config.sources import (
    SubstackArticleSource,
    SubstackRssSource,
)
from tree.config.settings import settings
from tree.data.batch import gather_isolated
from tree.data.substack.substack import (
    as_feed_entry,
    extract_document,
    fetch_and_extract,
    fetch_feed,
    load_document,
)
from tree.db import init_mongodb
from tree.entities.documents import Document

logger = logging.getLogger(__name__)

_NormalizedItem = tuple[Document, dict]

_WorkItem = _NormalizedItem | str


@task(name="fetch-substack-rss-feed", retries=3, retry_delay_seconds=5)
async def fetch_rss_feed(feed_url: str) -> list[dict]:
    return await fetch_feed(feed_url)


@task(name="extract-substack-article-batch", retries=3, retry_delay_seconds=5)
async def extract_article_batch(
    article_urls: list[str], user_id: PydanticObjectId
) -> list[_NormalizedItem]:
    async def _resolve(url: str) -> _NormalizedItem:
        return await _resolve_article(url, user_id)

    resolved, failures = await gather_isolated(article_urls, _resolve)
    if failures:
        logger.warning(
            "Article scrape failed for %d/%d URLs", failures, len(article_urls)
        )
    return resolved


@task(name="load-substack-batch", retries=3, retry_delay_seconds=5)
async def load_batch(items: list[_NormalizedItem]) -> list[Document]:
    async def _load(item: _NormalizedItem) -> Document | None:
        return await load_document(*item)

    ingested, failures = await gather_isolated(items, _load)
    if failures:
        logger.warning("load_batch: %d/%d items failed", failures, len(items))
    return ingested


async def _resolve_feed(
    feed: SubstackRssSource, user_id: PydanticObjectId
) -> list[_NormalizedItem]:
    """Build the items from the feed itself, which already holds the article content.

    The feed lists its newest item first, so the slice keeps the newest items.
    """

    entries = (await fetch_rss_feed(feed.uri))[: feed.max_items]
    return [(extract_document(entry, user_id), entry) for entry in entries]


async def _resolve_article(url: str, user_id: PydanticObjectId) -> _NormalizedItem:
    doc, body_html = await fetch_and_extract(url, user_id)
    return doc, as_feed_entry(body_html)


@flow(name="ingest-substack-batch-etl", log_prints=True, validate_parameters=False)
async def ingest_substack_batch(
    entries: list[SubstackRssSource | SubstackArticleSource],
    user_id: PydanticObjectId,
) -> list[Document]:
    """Ingest RSS feeds and single articles in chunks.

    The work list holds the RSS items first, then the article URLs. Each chunk
    scrapes only its own URLs.
    """

    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )

    feeds = [e for e in entries if isinstance(e, SubstackRssSource)]
    article_urls = [e.uri for e in entries if isinstance(e, SubstackArticleSource)]

    work: list[_WorkItem] = []

    if feeds:

        async def _resolve_feed_items(feed: SubstackRssSource) -> list[_NormalizedItem]:
            return await _resolve_feed(feed, user_id)

        per_feed, failures = await gather_isolated(feeds, _resolve_feed_items)
        if failures:
            logger.warning("Feed resolve failed for %d/%d feeds", failures, len(feeds))
        work.extend(item for feed_items in per_feed for item in feed_items)

    work.extend(article_urls)

    if not work:
        logger.info("Substack: no resolvable items in shard")
        return []

    ingested: list[Document] = []
    for chunk in batched(work, app_config.data.batch_size):
        items = [item for item in chunk if not isinstance(item, str)]
        chunk_urls = [item for item in chunk if isinstance(item, str)]
        if chunk_urls:
            items.extend(await extract_article_batch(chunk_urls, user_id))
        ingested.extend(await load_batch(items))
        logger.info("Substack chunk processed: %d ingested so far", len(ingested))

    logger.info(
        "Substack: ingested %d items (%d feeds, %d single articles)",
        len(ingested),
        len(feeds),
        len(article_urls),
    )
    return ingested
