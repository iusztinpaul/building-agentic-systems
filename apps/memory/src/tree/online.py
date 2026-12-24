"""Realtime ingestion of one source, from fetching to indexing.

This module sits at the top level because it imports both the data and the
memory package, and neither may import the other.
"""

import logging
from typing import Any

from beanie import PydanticObjectId
from prefect import flow, tags
from prefect.deployments import run_deployment
from pydantic import BaseModel, Field, TypeAdapter

from tree.config.settings import settings
from tree.data.online_pipeline import (
    ConversationSource,
    OnlineSource,
    UrlSource,
    online_ingest,
    source_uri_for,
    validate_url,
)
from tree.db import init_mongodb
from tree.entities.documents import Document, SourceType
from tree.entities.extraction_audit import (
    ExtractionDroppedField,
    ExtractionRejection,
)
from tree.entities.memory import MemoryEntry, NodeType, build_node_id
from tree.flow_runs import flow_run_status
from tree.memory.pipeline import memory_extract_etl_worker, memory_indexing
from tree.config.constants import (
    TAGS_INDEXING,
    TAG_DATA_PIPELINE,
    TAG_MEMORY_PIPELINE,
    TAG_ONLINE,
)
from tree.observability import (
    configure_opik,
    flush_opik,
    get_distributed_trace_headers,
    pipeline_metadata,
    span,
)

logger = logging.getLogger(__name__)

_ONLINE_METADATA = pipeline_metadata("data")

TAGS_ONLINE_PIPELINE = [TAG_DATA_PIPELINE, TAG_MEMORY_PIPELINE, TAG_ONLINE]
_ONLINE_SOURCE_ADAPTER: TypeAdapter[OnlineSource] = TypeAdapter(OnlineSource)

MAX_SOURCE_PAYLOAD_BYTES = 400_000


@flow(name="online-pipeline", log_prints=True)
async def online_pipeline(
    source: Any,
    user_id: PydanticObjectId,
    run_extraction: bool = True,
    opik_trace_headers: dict[str, str] | None = None,
) -> str | None:
    """Ingest one source, then extract and index it, in one flow run.

    Extraction runs the worker flow inline instead of the coordinator. The
    coordinator waits for child runs, so concurrent ingests could fill the
    ``serve(limit)`` pool with waiting parents and starve their children. The
    inline flows do not inherit the deployment tags, so they are tagged here.

    A failed extraction fails the run. Retry it with
    ``make memory-run-memory-pipeline MODE=online SOURCE_URIS=<uri>``. A second
    ingest would find a duplicate and skip the extraction.

    ``source`` is a ``dict`` when the run comes from a deployment. Returns the id
    of the new document, or ``None`` for a duplicate.
    """

    configure_opik()
    try:
        with span(
            "online-pipeline",
            tags=TAGS_ONLINE_PIPELINE,
            trace_headers=opik_trace_headers,
            metadata=_ONLINE_METADATA,
        ):
            await init_mongodb(
                settings.mongo.mongo_uri.get_secret_value(),
                settings.mongo.mongo_initdb_database,
            )
            typed_source = (
                _ONLINE_SOURCE_ADAPTER.validate_python(source)
                if isinstance(source, dict)
                else source
            )
            if isinstance(typed_source, ConversationSource):
                await delete_changed_conversation(typed_source, user_id)
            document = await online_ingest(typed_source, user_id)
            if document is None:
                logger.info(
                    "Already ingested (duplicate): %s source", typed_source.type
                )
                return None
            if run_extraction:
                with tags(TAG_MEMORY_PIPELINE, TAG_ONLINE):
                    summary = await memory_extract_etl_worker(
                        user_id=user_id, document_ids=[str(document.id)]
                    )
                logger.info(
                    "Extracted document %s: %d nodes, %d edges written",
                    document.id,
                    summary.nodes_written,
                    summary.edges_written,
                )
                await _run_indexing(user_id)
            return str(document.id)
    finally:
        flush_opik()


def is_changed_conversation(stored: Document, source: OnlineSource) -> bool:
    return (
        isinstance(source, ConversationSource)
        and stored.source_type == SourceType.CONVERSATION
        and stored.content != source.text
    )


async def delete_changed_conversation(
    source: ConversationSource, user_id: PydanticObjectId
) -> None:
    """Delete the stored version of ``source`` and all that only it produced.

    A rerun after a crash must find what is left to delete. The edges therefore
    go before the nodes that identify them, and the document goes last. A row
    that other documents share only loses the document id. ``person:self`` stays,
    because it stands for the user.
    """

    stored = await Document.find_one(
        {"user_id": user_id, "source_uri": source_uri_for(source)}
    )
    if stored is None or not is_changed_conversation(stored, source):
        return

    memory = MemoryEntry.get_pymongo_collection()
    self_id = build_node_id(user_id, NodeType.PERSON, "self")
    orphans = {"user_id": user_id, "_id": {"$ne": self_id}, "sources": [stored.id]}
    orphan_ids = [row["_id"] async for row in memory.find(orphans, {"_id": 1})]
    await memory.delete_many(
        {
            "user_id": user_id,
            "kind": "edge",
            "$or": [
                {"source_node_id": {"$in": orphan_ids}},
                {"target_node_id": {"$in": orphan_ids}},
            ],
        }
    )
    await memory.delete_many({**orphans, "_id": {"$in": orphan_ids}})
    await memory.update_many(
        {"user_id": user_id, "sources": stored.id}, {"$pull": {"sources": stored.id}}
    )
    for audit in (ExtractionRejection, ExtractionDroppedField):
        await audit.find({"user_id": user_id, "document_id": stored.id}).delete()
    await Document.find({"user_id": user_id, "_id": stored.id}).delete()
    logger.info("Deleted the old version of %s: %s", stored.source_uri, stored.id)


async def _run_indexing(user_id: PydanticObjectId) -> None:
    """Index the user's memory without failing the ingest.

    The document and its rows are already stored, and the next indexing run embeds
    whatever this one missed.
    """

    try:
        with tags(*TAGS_INDEXING):
            await memory_indexing(user_id=user_id)
        logger.info("Indexed inline for user %s", user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Inline memory_indexing failed (%s: %s); nodes stay "
            "unembedded until the next indexing run",
            type(exc).__name__,
            exc,
        )


def validate_online_source(source: OnlineSource) -> None:
    """Check the URL and the payload size before a run is submitted.

    Dispatch is fire-and-forget, so any later error shows only in the flow run.
    Prefect caps the parameters of a flow run at about 512 KB, and
    :data:`MAX_SOURCE_PAYLOAD_BYTES` stays below that.
    """

    if isinstance(source, UrlSource):
        validate_url(source.uri)
    payload_bytes = len(source.model_dump_json().encode())
    if payload_bytes > MAX_SOURCE_PAYLOAD_BYTES:
        raise ValueError(
            f"Source payload is {payload_bytes} bytes — over the "
            f"{MAX_SOURCE_PAYLOAD_BYTES}-byte flow-run parameter cap. "
            "Split or summarize the content and retry."
        )


class IngestReceipt(BaseModel):
    """The **Ingest receipt** of a submitted source.

    ``Document._id`` is random, so a caller identifies a document by
    ``(user_id, source_uri)``.
    """

    source_uri: str = Field(
        description=(
            "The Document's natural key for this source, derived by "
            "``source_uri_for`` — the SAME string the leaf pipeline stores."
        )
    )
    duplicate: bool = Field(
        description=(
            "True when a non-LATENT Document for (user_id, source_uri) already "
            "existed at submit time; nothing was dispatched. A LATENT row is "
            "NOT a duplicate — the leaf upgrades it in place. Nor is a "
            "conversation whose text changed — the worker replaces it."
        )
    )
    document_id: str | None = Field(
        default=None,
        description=(
            "Set IFF ``duplicate``: the id is only known on the duplicate path "
            "(a dispatched run mints its Document later, on the worker)."
        ),
    )
    flow_run_id: str | None = Field(
        default=None,
        description="Set IFF a flow run was dispatched (never on a duplicate).",
    )
    status: str = Field(
        description=(
            "``duplicate``, or the new flow run's own Prefect state "
            "(``scheduled`` normally)."
        )
    )


async def find_duplicate(
    source: OnlineSource, user_id: PydanticObjectId
) -> IngestReceipt | None:
    """Return the receipt of an already ingested source, or ``None``.

    A ``LATENT`` document is a placeholder that the ingest upgrades in place, so it
    is not a duplicate. Neither is a conversation whose text changed, because the
    worker replaces the stored version.
    """

    source_uri = source_uri_for(source)
    existing = await Document.find_one({"user_id": user_id, "source_uri": source_uri})
    if (
        existing is None
        or existing.source_type == SourceType.LATENT
        or is_changed_conversation(existing, source)
    ):
        return None
    logger.info("Duplicate at submit time: %s", source_uri)
    return IngestReceipt(
        source_uri=source_uri,
        duplicate=True,
        document_id=str(existing.id),
        flow_run_id=None,
        status="duplicate",
    )


async def dispatch_online_pipeline(
    source: OnlineSource,
    user_id: PydanticObjectId,
    *,
    run_extraction: bool = True,
) -> IngestReceipt:
    """Submit ``source`` to the online pipeline and return without waiting.

    Beanie must be initialised. Two concurrent submits of the same source can both
    report ``duplicate=False``, and the worker still stores one document.
    """

    validate_online_source(source)

    if duplicate := await find_duplicate(source, user_id):
        return duplicate

    flow_run = await run_deployment(
        "online-pipeline/online-pipeline",
        parameters={
            "source": source.model_dump(mode="json"),
            "user_id": str(user_id),
            "run_extraction": run_extraction,
            "opik_trace_headers": get_distributed_trace_headers(),
        },
        timeout=0,
    )
    return IngestReceipt(
        source_uri=source_uri_for(source),
        duplicate=False,
        document_id=None,
        flow_run_id=str(flow_run.id),
        status=flow_run_status(flow_run),
    )
