"""
Realtime (online) ingestion orchestration — the one cross-pipeline flow.

Sits at the top level (like :mod:`tree.orchestrator`) because it spans BOTH
pipelines: the data step (``tree.data.online_pipeline.online_ingest``) and the
memory step (``memory_extract_etl_worker``). Neither pipeline package may
import the other; this module imports both.

Async-first: callers (MCP ingest tools + the CLI) funnel through
:func:`dispatch_online_pipeline`, which validates at the edge and answers an
:class:`IngestReceipt` — the Document's natural key plus a submit-time duplicate
verdict. A new source fires the ``online-pipeline`` core deployment
fire-and-forget: ONE flow run on a Prefect worker ingests it into ``documents``,
runs the extraction worker inline AND runs the trailing indexing inline. Dispatch
REQUIRES a reachable Prefect API with that deployment registered; there is no
in-process fallback, so submission failures propagate to the caller.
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

# Spans/deployment tags for the end-to-end run: it IS both pipelines, online.
TAGS_ONLINE_PIPELINE = [TAG_DATA_PIPELINE, TAG_MEMORY_PIPELINE, TAG_ONLINE]
_ONLINE_SOURCE_ADAPTER: TypeAdapter[OnlineSource] = TypeAdapter(OnlineSource)

# Prefect caps flow-run parameter payloads (~512KB server-side)
MAX_SOURCE_PAYLOAD_BYTES = 400_000


@flow(name="online-pipeline", log_prints=True)
async def online_pipeline(
    source: Any,
    user_id: PydanticObjectId,
    run_extraction: bool = True,
    opik_trace_headers: dict[str, str] | None = None,
) -> str | None:
    """The realtime ingest FLOW: data step + extraction, ONE run end-to-end.

    The online counterpart of :func:`tree.offline.offline_pipeline`, collapsed for a
    single source. Callers never invoke it directly — they go through
    :func:`dispatch_online_pipeline`, which fires it as a deployment run.

    ``run_extraction`` (default true) runs the memory step INSIDE this run:
    the extraction WORKER as an inline subflow — deliberately the worker, not
    the coordinator. The worker is pure work (no ``run_deployment``, no
    waiting on child runs), so N concurrent online ingests can never become N
    waiting parents starving their own children out of the ``serve(limit)``
    pool. A single document needs no shard fan-out, which is all the
    coordinator would add. ``memory_indexing`` then runs ONCE as an inline
    subflow (:func:`_run_indexing`), mirroring the coordinator's
    index-once-after-extraction contract — since ``free-tier-deployments``
    indexing is a flow, not a deployment.

    ``source`` arrives JSON-serialized (a ``dict``) when dispatched via a
    deployment; already-typed :data:`OnlineSource` objects pass through
    unchanged — the same coercion contract as ``offline_pipeline._coerce_sources``.

    Observability: configures Opik at entry (worker-subprocess-safe) and owns one
    span; ``opik_trace_headers`` forwarded by the dispatcher nests it under the
    caller's trace across the process hop (same pattern as ``data_etl_worker``).

    Returns the ingested document id (a caller polling the run to completion can
    recover it from the flow-run result), or ``None`` for a duplicate. A
    failed extraction fails THIS run (visible, retryable via
    ``make memory-run-memory-pipeline MODE=online DOC_IDS=<id>`` or
    ``SOURCE_URIS=<uri>`` — the key the **Ingest receipt** carries; a
    plain re-run would dedupe on the data step and skip the memory step).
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
                # Inline subflow: tagged at the call site, since it inherits
                # neither this run's deployment tags nor the worker deployment's.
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
        # Fail-open telemetry flush — the worker subprocess exits after the run.
        flush_opik()


async def delete_changed_conversation(
    source: ConversationSource, user_id: PydanticObjectId
) -> bool:
    """Delete the stored conversation of ``source``'s key when its text differs.

    Runs on the worker before the leaf insert, so a failed submit never loses
    the old version. Every query is scoped by ``user_id``. Order is repeat-safe:
    edges touching the rows to delete go first, then the rows only this
    Document sourced, then this Document's id is ``$pull``-ed from the shared
    rows, then the Document. ``person:self`` is never deleted.

    Returns ``True`` when a stored conversation was replaced, ``False`` when
    nothing was stored, the stored row is not a conversation, or its text is
    identical.
    """

    source_uri = source_uri_for(source)
    existing = await Document.find_one({"user_id": user_id, "source_uri": source_uri})
    if (
        existing is None
        or existing.source_type != SourceType.CONVERSATION
        or existing.content == source.text
    ):
        return False

    doc_id = existing.id
    collection = MemoryEntry.get_pymongo_collection()
    self_id = build_node_id(user_id, NodeType.PERSON, "self")

    sole_source = {
        "user_id": user_id,
        "_id": {"$ne": self_id},
        "sources": {"$all": [doc_id], "$size": 1},
    }
    doomed_ids = [row["_id"] async for row in collection.find(sole_source, {"_id": 1})]
    if doomed_ids:
        await collection.delete_many(
            {
                "user_id": user_id,
                "kind": "edge",
                "$or": [
                    {"source_node_id": {"$in": doomed_ids}},
                    {"target_node_id": {"$in": doomed_ids}},
                ],
            }
        )
        await collection.delete_many({"user_id": user_id, "_id": {"$in": doomed_ids}})
    await collection.update_many(
        {"user_id": user_id, "sources": doc_id}, {"$pull": {"sources": doc_id}}
    )
    await Document.find({"_id": doc_id, "user_id": user_id}).delete()
    logger.info("Deleted changed conversation for replacement: %s", source_uri)
    return True


async def _run_indexing(user_id: PydanticObjectId) -> None:
    """Run the trailing ``memory_indexing`` flow ONCE, inline, fail-open.

    Indexing stopped being a deployment with ``free-tier-deployments``, so this
    is an inline subflow of the current ``online-pipeline`` run instead of a
    submitted flow run. Opik nesting is preserved WITHOUT passing headers: the
    subflow runs in THIS process, inside this flow's span, so its span nests via
    the in-process context — the same reason the inline
    ``memory_extract_etl_worker`` call above forwards none. (The deleted
    deployment call passed no headers either.)

    Fail-open, unchanged: a failure is WARNING-logged and NEVER fails the ingest —
    the document and its graph content are already durable, and any later
    indexing run (it is a global backfill over unembedded nodes) covers the gap.
    """

    try:
        with tags(*TAGS_INDEXING):
            await memory_indexing(user_id=user_id)
        logger.info("Indexed inline for user %s", user_id)
    except Exception as exc:  # noqa: BLE001 — indexing gap, not an ingest failure.
        logger.warning(
            "Inline memory_indexing failed (%s: %s); nodes stay "
            "unembedded until the next indexing run",
            type(exc).__name__,
            exc,
        )


def validate_online_source(source: OnlineSource) -> None:
    """Cheap edge validation run BEFORE submitting a deployment run — no I/O.

    Deployment dispatch is fire-and-forget, so anything not validated here
    surfaces only as a remote flow-run failure. Checks what a caller can get
    wrong synchronously: URL shape (:func:`validate_url`) and the flow-run
    parameter payload cap.

    Raises:
        ValueError: invalid URL, or payload over :data:`MAX_SOURCE_PAYLOAD_BYTES`
            (the caller should split or summarize the content and retry).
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
    """What an ingest submit answers: the Document's natural key + the verdict.

    The **Ingest receipt** of ADR-008 §1, returned by
    :func:`dispatch_online_pipeline` and serialized by the three MCP ingest
    tools. ``Document._id`` stays a random ObjectId, so identity is
    ``(user_id, source_uri)`` — the same key every leaf dedupes on and the
    operator retries with (``SOURCE_URIS=<uri>``).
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
            "NOT a duplicate — the leaf upgrades it in place."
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


async def dispatch_online_pipeline(
    source: OnlineSource,
    user_id: PydanticObjectId,
    *,
    run_extraction: bool = True,
) -> IngestReceipt:
    """Submit ``source`` to the online pipeline; the ONE entry point for callers.

    Async-first: validates at the edge, derives the Document's natural key
    (:func:`tree.data.online_pipeline.source_uri_for`), then does ONE indexed
    pre-flight ``Document.find_one`` on ``(user_id, source_uri)``:

    * a non-LATENT hit answers ``duplicate=True`` with the existing
      ``document_id`` and dispatches NOTHING (a LATENT row is a placeholder the
      leaf upgrades in place, so it is not a duplicate); a stored conversation
      whose text differs from the submitted text is NOT a duplicate either: it is
      dispatched and the worker replaces the old version;
    * a miss or LATENT hit fires the ``online-pipeline`` core deployment
      fire-and-forget (``timeout=0``) — ONE worker-side flow run does the data
      step AND the extraction, so the caller returns in the time it takes to
      create a flow run.

    ``duplicate`` is the verdict KNOWN AT SUBMIT TIME: two concurrent submits of
    the same ``source_uri`` can both read ``False``, and the worker still dedupes
    them on its ``DuplicateKeyError`` path (one Document either way).

    Callers must have Beanie initialised (``mcp/server.py``, ``cli.py`` both do).
    Dispatch requires a reachable Prefect API with the deployment registered;
    submission failures (unreachable API, missing deployment, parameter
    validation, auth) PROPAGATE — a caller must see them rather than have them
    silently swapped for a long blocking in-process run.

    Raises:
        ValueError: from :func:`validate_online_source` (bad URL / oversized
            payload) — the only failure raised before a run exists; ingest
            errors live in the flow run.
    """

    validate_online_source(source)

    source_uri = source_uri_for(source)
    existing = await Document.find_one({"user_id": user_id, "source_uri": source_uri})
    changed_conversation = (
        isinstance(source, ConversationSource)
        and existing is not None
        and existing.source_type == SourceType.CONVERSATION
        and existing.content != source.text
    )
    if (
        existing is not None
        and existing.source_type != SourceType.LATENT
        and not changed_conversation
    ):
        logger.info("Duplicate at submit time: %s", source_uri)
        return IngestReceipt(
            source_uri=source_uri,
            duplicate=True,
            document_id=str(existing.id),
            flow_run_id=None,
            status="duplicate",
        )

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
        source_uri=source_uri,
        duplicate=False,
        document_id=None,
        flow_run_id=str(flow_run.id),
        status=flow_run_status(flow_run),
    )
