"""Insert of a new document that can race with a LATENT placeholder."""

import logging

from pymongo.errors import DuplicateKeyError

from tree.entities.documents import Document, SourceType

logger = logging.getLogger(__name__)


async def insert_or_upgrade_latent(doc: Document) -> Document | None:
    """Insert ``doc``, or replace the LATENT placeholder that was stored first.

    The items of a batch load concurrently. While one article is between its
    duplicate check and its insert, another article that links to it can insert
    a placeholder for it. The unique index on ``(user_id, source_uri)`` then
    rejects the real document. Skipping it would lose the article.

    Returns ``None`` when a real document was stored first.
    """

    try:
        await doc.insert()
        return doc
    except DuplicateKeyError:
        existing = await Document.find_one(
            {"user_id": doc.user_id, "source_uri": doc.source_uri}
        )
        if existing is None or existing.source_type != SourceType.LATENT:
            logger.debug("Skipping concurrent duplicate: %s", doc.source_uri)
            return None

    doc.id = existing.id
    await doc.replace()
    logger.info("Upgraded concurrently created latent document: %s", doc.source_uri)
    return doc
