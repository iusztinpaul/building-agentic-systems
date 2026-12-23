"""MongoDB bootstrap and the **Mode reset**."""

import logging

from beanie import init_beanie
from pydantic import BaseModel
from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from tree.config.app_config import MemoryMode, app_config
from tree.config.settings import settings
from tree.entities.clusters import MEMORY_CLUSTERS_COLLECTION, MemoryCluster
from tree.entities.documents import Document
from tree.entities.extraction_audit import (
    ExtractionDroppedField,
    ExtractionRejection,
)
from tree.entities.graph_files import (
    GRAPH_FILE_TTL_INDEX,
    GRAPH_FILES_COLLECTION,
    GraphFile,
    graph_file_indexes,
)
from tree.entities.memory import MEMORY_COLLECTION, MemoryEntry, memory_indexes
from tree.entities.meta_state import KnowledgeGraphMetaState
from tree.entities.sessions import Session
from tree.entities.users import User

logger = logging.getLogger(__name__)

ALL_DOCUMENT_MODELS = [
    Document,
    MemoryEntry,
    MemoryCluster,
    KnowledgeGraphMetaState,
    Session,
    User,
    ExtractionRejection,
    ExtractionDroppedField,
    GraphFile,
]


async def init_mongodb(uri: str, database: str) -> AsyncMongoClient:
    """Connect to MongoDB and initialise Beanie for the configured **Memory mode**.

    Beanie creates the declared indexes at init, so the index sets are bound first.
    The TTL of ``graph_files`` is reconciled first too. A live index with another
    ``expireAfterSeconds`` would fail the boot with IndexOptionsConflict (code 85).
    """

    client = AsyncMongoClient(uri, tz_aware=True)
    MemoryEntry.Settings.indexes = memory_indexes(app_config.memory.mode)
    ttl_seconds = await reconcile_graph_file_ttl(
        client[database], app_config.mcp.graph_file_ttl_seconds
    )
    GraphFile.Settings.indexes = graph_file_indexes(ttl_seconds)
    await init_beanie(database=client[database], document_models=ALL_DOCUMENT_MODELS)

    return client


async def reconcile_graph_file_ttl(db: AsyncDatabase, ttl_seconds: int) -> int:
    """Set the live TTL of ``graph_files`` and return the TTL in force.

    When ``collMod`` fails, the live TTL is returned, because declaring the
    configured one would crash ``init_beanie``. The error is logged and not raised,
    because a stale TTL must not stop the server.
    """

    live_ttl: int | None = None
    try:
        indexes = await db[GRAPH_FILES_COLLECTION].index_information()
        ttl_index = indexes.get(GRAPH_FILE_TTL_INDEX)
        if ttl_index is None:
            return ttl_seconds
        live_ttl = ttl_index.get("expireAfterSeconds")
        if live_ttl == ttl_seconds:
            return ttl_seconds
        await db.command(
            {
                "collMod": GRAPH_FILES_COLLECTION,
                "index": {
                    "name": GRAPH_FILE_TTL_INDEX,
                    "expireAfterSeconds": ttl_seconds,
                },
            }
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("graph_files TTL reconcile skipped: %s", exc)
        return ttl_seconds if live_ttl is None else live_ttl

    logger.info(
        "graph_files %s: expireAfterSeconds %s → %s",
        GRAPH_FILE_TTL_INDEX,
        live_ttl,
        ttl_seconds,
    )
    return ttl_seconds


MODE_BOUND_COLLECTIONS: tuple[str, ...] = (
    MEMORY_COLLECTION,
    MEMORY_CLUSTERS_COLLECTION,
)
_KEPT_COLLECTIONS: tuple[str, ...] = (Document.Settings.name, User.Settings.name)


class ModeResetReport(BaseModel):
    """Row counts of a **Mode reset**, taken before any drop."""

    env_target: str
    target: str
    database: str
    configured_mode: MemoryMode
    dropped: dict[str, int]
    kept: dict[str, int]
    pending_documents: int
    dry_run: bool


async def reset_memory_mode(
    client: AsyncMongoClient, database: str, *, env_target: str, dry_run: bool
) -> ModeResetReport:
    """Drop, for all users, the collections that depend on the **Memory mode**.

    The other collections stay valid:

    * ``documents``: every **Document** becomes pending again, because it counts as
      ingested only while a ``memory`` row lists its id in ``sources``.
    * ``users`` and ``sessions``: ``User.ensure_self_person`` re-creates
      ``person:self`` at the next graphrag run.
    * ``knowledge_graph_meta_state``: the rebuilt rows have a newer ``updated_at``
      than the dream watermark, so the next dream run sees them.
    * ``extraction_rejections`` and ``extraction_dropped_fields``: nothing joins on
      their stale ``chunk_id`` values.

    Beanie must not be initialised on ``client`` first, because it would create
    indexes right before the drop.
    """

    db = client[database]
    dropped = {
        name: await db[name].count_documents({}) for name in MODE_BOUND_COLLECTIONS
    }
    kept = {name: await db[name].count_documents({}) for name in _KEPT_COLLECTIONS}
    pending_documents = await db[Document.Settings.name].count_documents(
        {"content": {"$ne": None}}
    )

    if not dry_run:
        for name, rows in dropped.items():
            await db.drop_collection(name)
            logger.info("Dropped %s (%d rows)", name, rows)

    return ModeResetReport(
        env_target=env_target,
        target=settings.mongo.redacted_target(),
        database=database,
        configured_mode=app_config.memory.mode,
        dropped=dropped,
        kept=kept,
        pending_documents=pending_documents,
        dry_run=dry_run,
    )
