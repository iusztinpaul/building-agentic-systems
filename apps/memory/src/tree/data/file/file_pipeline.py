"""Prefect flow for file ingestion."""

import logging

from beanie import PydanticObjectId
from prefect import flow

from tree.data.file.file import load_file_document
from tree.entities.documents import Document
from tree.config.constants import TAGS_DATA_ONLINE
from tree.observability import (
    configure_opik,
    flush_opik,
    pipeline_metadata,
    span,
)

logger = logging.getLogger(__name__)

_FILE_TAGS = TAGS_DATA_ONLINE
_FILE_METADATA = pipeline_metadata("file")


@flow(name="ingest-file-etl", log_prints=True, retries=3, retry_delay_seconds=5)
async def ingest_file(
    file_path: str,
    content: str,
    user_id: PydanticObjectId,
    title: str | None = None,
) -> Document | None:
    """Ingest one file and return its document, or ``None`` for a duplicate.

    The caller must initialise MongoDB first. The body is one idempotent write, so
    the flow retries as a whole and has no tasks. Each attempt has its own Opik
    trace.
    """

    configure_opik()
    try:
        with span("ingest-file-etl", tags=_FILE_TAGS, metadata=_FILE_METADATA):
            result = await load_file_document(file_path, content, user_id, title)
    finally:
        flush_opik()

    if result:
        logger.info("Ingested file: %s", file_path)
    else:
        logger.info("Skipped duplicate file: %s", file_path)

    return result
