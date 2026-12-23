"""File ingestion.

The file exists only on the caller's machine. The caller reads it with
:func:`read_file` and passes the text to the pipeline, which never opens a file.
"""

import logging
from datetime import UTC, datetime
from pathlib import Path

from beanie import PydanticObjectId

from tree.data.substack.substack import html_to_plain_text
from tree.data.persist import insert_or_upgrade_latent
from tree.entities.documents import Document, SourceType

logger = logging.getLogger(__name__)

_SUPPORTED_EXTENSIONS = {".txt", ".md", ".html"}


def read_file(file_path: str) -> str:
    path = Path(file_path).resolve()

    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if path.is_dir():
        raise IsADirectoryError(f"Path is a directory, not a file: {path}")

    suffix = path.suffix.lower()
    if suffix not in _SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{suffix}'. "
            f"Supported: {', '.join(sorted(_SUPPORTED_EXTENSIONS))}"
        )

    raw = path.read_text(encoding="utf-8")

    if suffix == ".html":
        return html_to_plain_text(raw)

    return raw


def file_source_uri(file_path: str) -> str:
    """Return the ``file://`` URI that identifies the file.

    The path is not resolved, because it belongs to the caller's machine. Pass an
    absolute path to get a stable key.
    """

    return f"file://{Path(file_path)}"


async def load_file_document(
    file_path: str,
    content: str,
    user_id: PydanticObjectId,
    title: str | None = None,
) -> Document | None:
    """Store the text of a file and return its document, or ``None`` for a duplicate."""

    if not content.strip():
        raise ValueError("File content must not be empty.")

    path = Path(file_path)
    source_uri = file_source_uri(file_path)

    existing = await Document.find_one({"user_id": user_id, "source_uri": source_uri})
    if existing is not None:
        if existing.source_type != SourceType.LATENT:
            logger.info("File already ingested: %s", source_uri)
            return None

        existing.source_type = SourceType.FILE
        existing.title = title or path.name
        existing.content = content
        existing.date = datetime.now(tz=UTC)
        await existing.replace()
        logger.info("Upgraded LATENT document for file: %s", source_uri)
        return existing

    doc = Document(
        source_type=SourceType.FILE,
        source_uri=source_uri,
        user_id=user_id,
        title=title or path.name,
        content=content,
        date=datetime.now(tz=UTC),
    )

    if await insert_or_upgrade_latent(doc) is None:
        logger.info("File already ingested (race condition): %s", source_uri)
        return None

    logger.info("Ingested file document: %s", source_uri)
    return doc
