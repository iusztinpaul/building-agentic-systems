"""Prefect flow for conversation ingestion."""

import logging
from datetime import datetime

from beanie import PydanticObjectId
from prefect import flow

from tree.data.conversation.conversation import load_conversation_document
from tree.entities.documents import Document
from tree.config.constants import TAGS_DATA_ONLINE
from tree.observability import (
    configure_opik,
    flush_opik,
    pipeline_metadata,
    span,
)

logger = logging.getLogger(__name__)

_CONVERSATION_TAGS = TAGS_DATA_ONLINE
_CONVERSATION_METADATA = pipeline_metadata("conversation")


@flow(
    name="ingest-conversation-etl",
    log_prints=True,
    retries=3,
    retry_delay_seconds=5,
)
async def ingest_conversation(
    conversation_text: str,
    user_id: PydanticObjectId,
    title: str | None = None,
    session_uri: str | None = None,
    session_started_at: datetime | None = None,
) -> Document | None:
    """Ingest one conversation and return its document, or ``None`` for a duplicate.

    The caller must initialise MongoDB first. The body is one idempotent write, so
    the flow retries as a whole and has no tasks. Each attempt has its own Opik
    trace.
    """

    configure_opik()
    try:
        with span(
            "ingest-conversation-etl",
            tags=_CONVERSATION_TAGS,
            metadata=_CONVERSATION_METADATA,
        ):
            result = await load_conversation_document(
                conversation_text,
                user_id,
                title=title,
                session_uri=session_uri,
                session_started_at=session_started_at,
            )
    finally:
        flush_opik()

    if result is None:
        logger.info("Conversation already ingested, skipping.")
        return None

    logger.info("Ingested conversation: %s", result.source_uri)
    return result
