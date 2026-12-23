"""Prefect flows and tasks that ingest web pages.

A batch is extracted and loaded chunk by chunk. This bounds the memory in use,
and a task retry pays again for one chunk only.
"""

import logging
from itertools import batched

from beanie import PydanticObjectId
from prefect import flow, task

from tree.config.app_config import app_config
from tree.config.sources import WebSource
from tree.config.settings import settings
from tree.data.batch import gather_isolated
from tree.data.web.web import fetch_and_extract_web, load_web_document
from tree.db import init_mongodb
from tree.entities.documents import Document

logger = logging.getLogger(__name__)


async def _ingest_web_url_one(url: str, user_id: PydanticObjectId) -> Document | None:
    doc = await fetch_and_extract_web(url, user_id)
    result = await load_web_document(doc)

    if result:
        logger.info("Ingested web URL: %s", url)
    else:
        logger.info("Skipped duplicate web URL: %s", url)

    return result


@flow(name="ingest-web-url-etl", log_prints=True, retries=2, retry_delay_seconds=5)
async def ingest_web_url(url: str, user_id: PydanticObjectId) -> Document | None:
    """Ingest one URL in its own flow run, for the MCP ``ingest_url`` router.

    Each attempt is a billable Bright Data request, so ``retries`` stays at 2. A
    retry never inserts twice because the load skips known URLs.
    """

    return await _ingest_web_url_one(url, user_id)


@task(name="extract-web-batch", retries=2, retry_delay_seconds=5)
async def extract_batch(urls: list[str], user_id: PydanticObjectId) -> list[Document]:
    """Scrape each URL of one chunk, and skip the URLs that fail.

    A retry pays again for every URL in the chunk, so ``retries`` stays at 2.
    """

    async def _extract(url: str) -> Document:
        return await fetch_and_extract_web(url, user_id)

    extracted, failures = await gather_isolated(urls, _extract)
    if failures:
        logger.warning(
            "extract_batch: %d/%d URLs failed to scrape", failures, len(urls)
        )
    return extracted


@task(name="load-web-batch", retries=3, retry_delay_seconds=5)
async def load_batch(docs: list[Document]) -> list[Document]:
    """Persist each document of one chunk, and return the ones that are new.

    A retry never inserts twice because the load skips known URLs.
    """

    ingested, failures = await gather_isolated(docs, load_web_document)
    if failures:
        logger.warning("load_batch: %d/%d web documents failed", failures, len(docs))
    return ingested


@flow(name="ingest-web-url-batch-etl", log_prints=True)
async def ingest_web_url_batch(
    urls: list[str], user_id: PydanticObjectId
) -> list[Document]:
    """Ingest URLs in chunks of ``app_config.data.batch_size``."""

    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )

    ingested: list[Document] = []
    for chunk in batched(urls, app_config.data.batch_size):
        extracted = await extract_batch(list(chunk), user_id)
        ingested.extend(await load_batch(extracted))
        logger.info("Web chunk processed: %d ingested so far", len(ingested))

    logger.info("Ingested %d web URLs out of %d", len(ingested), len(urls))

    return ingested


async def ingest_web_batch(
    entries: list[WebSource], user_id: PydanticObjectId
) -> list[Document]:
    """Adapt typed web sources to ``ingest_web_url_batch`` for the offline dispatch."""

    return await ingest_web_url_batch([e.uri for e in entries], user_id)
