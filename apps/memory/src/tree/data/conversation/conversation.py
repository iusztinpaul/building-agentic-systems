"""Storage of raw conversation text as documents."""

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId
from pymongo.errors import DuplicateKeyError

from tree.entities.documents import Document, SourceType, clean_source_uri

logger = logging.getLogger(__name__)


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def conversation_source_uri(text: str, session_uri: str | None) -> str:
    """Return the cleaned ``session_uri``, or a URI made from the content hash.

    The caller must keep ``session_uri`` stable for a session, for example
    ``claude-session://abc123``. Without it, the same text is stored only once
    per user.
    """

    if session_uri is None:
        return f"conversation://{_content_hash(text)}"
    if not session_uri.strip():
        raise ValueError(
            "session_uri must not be empty when supplied; pass None to fall "
            "back to the content-hash source_uri."
        )
    return clean_source_uri(session_uri)


def _normalize_session_started_at(value: datetime) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(
            "session_started_at must be timezone-aware (UTC); got a naive datetime."
        )
    if value.tzinfo is not UTC:
        return value.astimezone(UTC)
    return value


async def load_conversation_document(
    conversation_text: str,
    user_id: PydanticObjectId,
    title: str | None = None,
    session_uri: str | None = None,
    session_started_at: datetime | None = None,
) -> Document | None:
    """Store a conversation and return its document, or ``None`` for a duplicate.

    Raises:
        ValueError: The text or ``session_uri`` is blank, or
            ``session_started_at`` is naive.
    """

    if not conversation_text.strip():
        raise ValueError("Conversation text must not be empty.")

    source_uri = conversation_source_uri(conversation_text, session_uri)

    metadata: dict[str, Any] = {}
    if session_started_at is not None:
        metadata["session_started_at"] = _normalize_session_started_at(
            session_started_at
        )

    now = datetime.now(tz=UTC)

    existing = await Document.find_one({"user_id": user_id, "source_uri": source_uri})
    if existing is not None:
        logger.info("Conversation already ingested: %s", source_uri)
        return None

    doc = Document(
        source_type=SourceType.CONVERSATION,
        source_uri=source_uri,
        user_id=user_id,
        title=title or f"Conversation {now.isoformat()}",
        content=conversation_text,
        date=now,
        metadata=metadata,
    )

    try:
        await doc.insert()
    except DuplicateKeyError:
        logger.info("Conversation already ingested (race condition): %s", source_uri)
        return None

    logger.info("Ingested conversation document: %s", source_uri)
    return doc
