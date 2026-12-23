"""The **Thin MCP flow** for a single Substack article."""

import logging

from beanie import PydanticObjectId
from prefect import flow

from tree.data.substack.substack import (
    fetch_and_extract,
    load_article_document,
)
from tree.entities.documents import Document

logger = logging.getLogger(__name__)


async def _ingest_substack_article_one(
    article_url: str, user_id: PydanticObjectId
) -> Document | None:
    doc, body_html = await fetch_and_extract(article_url, user_id)
    result = await load_article_document(doc, body_html)

    if result:
        logger.info("Ingested article: %s", article_url)
    else:
        logger.info("Skipped duplicate article: %s", article_url)

    return result


@flow(
    name="ingest-substack-article-etl",
    log_prints=True,
    retries=3,
    retry_delay_seconds=5,
)
async def ingest_substack_article(
    article_url: str, user_id: PydanticObjectId
) -> Document | None:
    """Ingest one article and return its document, or ``None`` for a duplicate.

    The flow retries as a whole, which is safe because the load skips duplicates.
    An insert can succeed on the server before the attempt fails. The retry then
    returns ``None`` although the article is stored.
    """

    return await _ingest_substack_article_one(article_url, user_id)
