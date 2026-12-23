import asyncio
import logging

from beanie import PydanticObjectId
from prefect import flow, task

from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.config.sources import HuggingFaceDatasetSource
from tree.data.batch import gather_isolated
from tree.data.huggingface.arxiv_dataset import (
    extract_document as _extract_document,
    fetch_dataset_batches as _fetch_dataset_batches,
    fetch_paper_content as _fetch_paper_content,
    load_document as _load_document,
)
from tree.db import init_mongodb
from tree.entities.documents import Document

logger = logging.getLogger(__name__)

ARXIV_DATASET_ID = "librarian-bots/arxiv-metadata-snapshot"


def arxiv_window_entries(
    entry: HuggingFaceDatasetSource,
) -> list[HuggingFaceDatasetSource]:
    """Split a dataset entry into **Window**s that cover ``[0, max_samples)``.

    The last window takes the remainder. There are never more windows than rows,
    so no window is empty. The windows are copies, because the configured entry is
    shared and must not change.
    """

    max_samples = entry.max_samples
    if max_samples <= 0:
        return []

    if entry.num_workers <= 1:
        return [entry.model_copy()]

    effective_workers = min(entry.num_workers, max_samples)
    window_size = max_samples // effective_workers

    windows: list[HuggingFaceDatasetSource] = []
    for i in range(effective_workers):
        offset = i * window_size
        is_last = i == effective_workers - 1
        window_max_samples = max_samples - offset if is_last else window_size
        windows.append(
            entry.model_copy(
                update={"offset": offset, "max_samples": window_max_samples}
            )
        )
    return windows


async def transform_batch(
    batch: list[dict], user_id: PydanticObjectId
) -> list[Document]:
    documents = [_extract_document(entry, user_id) for entry in batch]
    return [doc for doc in documents if doc is not None]


@task(name="enrich-arxiv-batch", retries=3, retry_delay_seconds=5)
async def enrich_batch(docs: list[Document], concurrency: int) -> list[Document]:
    """Fetch the full text of each paper.

    A paper whose fetch fails stays in the batch without content, because the
    text is optional and the document is not. ``gather_isolated`` would drop it.
    """

    semaphore = asyncio.Semaphore(concurrency)

    async def _enrich(doc: Document) -> Document:
        async with semaphore:
            content = await _fetch_paper_content(doc.source_uri)
        if content:
            doc.content = content
        return doc

    results = await asyncio.gather(
        *[_enrich(doc) for doc in docs], return_exceptions=True
    )

    enriched: list[Document] = []
    for doc, result in zip(docs, results, strict=True):
        if isinstance(result, BaseException):
            logger.warning(
                "Failed to fetch content for %s; passing through empty",
                doc.source_uri,
                exc_info=result,
            )
            enriched.append(doc)
        else:
            enriched.append(result)
    return enriched


@task(name="load-arxiv-batch", retries=3, retry_delay_seconds=5)
async def load_batch(docs: list[Document]) -> list[Document]:
    ingested, failures = await gather_isolated(docs, _load_document)
    if failures:
        logger.warning("load_batch: %d/%d elements failed", failures, len(docs))
    return ingested


@flow(name="ingest-arxiv-dataset-etl", log_prints=True)
async def ingest_arxiv_dataset(
    entry: HuggingFaceDatasetSource,
    user_id: PydanticObjectId,
) -> list[Document]:
    """Ingest the **Window** of the arXiv dataset that ``entry`` describes.

    The flow does not read the source YAML, because the managed container may not
    have the ``sources/`` folder. The dataset stream is a generator, so it cannot
    be a task. It has no retries, because a retry would stream from row 0 again.
    """

    max_samples = entry.max_samples
    fetch_content = entry.fetch_content
    offset = entry.offset
    batch_size = app_config.data.batch_size
    concurrency = app_config.data.concurrency

    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )

    ingested: list[Document] = []

    for batch in _fetch_dataset_batches(max_samples, batch_size, offset=offset):
        documents = await transform_batch(batch, user_id)

        if fetch_content:
            documents = await enrich_batch(documents, concurrency)

        ingested.extend(await load_batch(documents))

        logger.info("Batch processed: %d ingested so far", len(ingested))

    logger.info("Ingested %d new arxiv documents", len(ingested))

    return ingested
