"""The data **Coordinator** and **Worker** flows."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from beanie import PydanticObjectId
from prefect import flow, get_run_logger, tags
from prefect.deployments import run_deployment
from pydantic import TypeAdapter

from tree.config.sources import (
    HuggingFaceDatasetSource,
    LocalFileSource,
    SourceEntry,
    SubstackArticleSource,
    SubstackRssSource,
    WebSource,
    YouTubeRssSource,
    YouTubeVideoSource,
)
from tree.config.settings import settings
from tree.config.sources import default_configured_sources, load_sources
from tree.data.batch import (
    item_failures_message,
    parse_items_failed,
    track_item_failures,
)
from tree.data.huggingface.arxiv_dataset_pipeline import (
    arxiv_window_entries,
    ingest_arxiv_dataset,
)

from tree.data.file.file_pipeline import ingest_local_file_batch
from tree.data.substack.substack_pipeline_batch import ingest_substack_batch
from tree.data.web.web_pipeline import ingest_web_batch
from tree.data.youtube.youtube_pipeline_batch import ingest_youtube_batch
from tree.db import init_mongodb
from tree.entities.documents import Document
from tree.entities.users import select_active_user_ids
from tree.flow_runs import PartialIngestError
from tree.config.constants import TAGS_DATA_OFFLINE
from tree.observability import (
    configure_opik,
    flush_opik,
    get_distributed_trace_headers,
    pipeline_metadata,
    span,
    tracked_span,
)
from tree.sharding import _shard_failure_reason

_DATA_TAGS = TAGS_DATA_OFFLINE
_DATA_METADATA = pipeline_metadata("data")

logger = logging.getLogger(__name__)

_SOURCES_ADAPTER: TypeAdapter[list[SourceEntry]] = TypeAdapter(list[SourceEntry])


_HUGGINGFACE_DATASET_HANDLERS: dict[
    str,
    Callable[[HuggingFaceDatasetSource, PydanticObjectId], Awaitable[list[Document]]],
] = {
    "librarian-bots/arxiv-metadata-snapshot": ingest_arxiv_dataset,
}


_BatchFn = Callable[[list[SourceEntry], PydanticObjectId], Awaitable[list[Document]]]


@dataclass(frozen=True)
class PlatformPipeline:
    source_types: tuple[type[SourceEntry], ...]
    batch_fn: _BatchFn
    label: str


_PLATFORM_PIPELINES: list[PlatformPipeline] = [
    PlatformPipeline(
        (SubstackRssSource, SubstackArticleSource),
        ingest_substack_batch,
        "Substack",
    ),
    PlatformPipeline(
        (YouTubeRssSource, YouTubeVideoSource),
        ingest_youtube_batch,
        "YouTube",
    ),
    PlatformPipeline(
        (LocalFileSource,),
        ingest_local_file_batch,
        "Local file",
    ),
    PlatformPipeline(
        (WebSource,),
        ingest_web_batch,
        "Web",
    ),
]


def _coerce_sources(sources: list[Any]) -> list[SourceEntry]:
    """Return the sources as typed entries.

    Prefect serializes flow-run parameters to JSON, so the entries that the
    **Coordinator** sends arrive as dicts. An in-process caller can pass typed
    entries.
    """

    if all(not isinstance(s, dict) for s in sources):
        return list(sources)
    return _SOURCES_ADAPTER.validate_python(sources)


@tracked_span("offline_ingest_batch", tags=_DATA_TAGS)
async def offline_ingest_batch(
    sources: list[SourceEntry],
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> list[Document]:
    """Ingest the sources, one **Platform** after the other.

    ``tracked_span`` consumes ``opik_trace_headers``. In-process subflows do not
    inherit the tags of the worker deployment, so each call sets them.
    """

    all_ingested: list[Document] = []

    for platform in _PLATFORM_PIPELINES:
        entries = [s for s in sources if isinstance(s, platform.source_types)]
        if entries:
            logger.info(
                "Starting %s pipeline with %d source(s)", platform.label, len(entries)
            )
            with tags(*_DATA_TAGS):
                docs = await platform.batch_fn(entries, user_id)
            all_ingested.extend(docs)
            logger.info("%s pipeline ingested %d documents", platform.label, len(docs))
        else:
            logger.info("%s pipeline skipped: no entries configured", platform.label)

    hf_entries = [s for s in sources if isinstance(s, HuggingFaceDatasetSource)]
    if hf_entries:
        for entry in hf_entries:
            handler = _HUGGINGFACE_DATASET_HANDLERS.get(entry.uri)
            if handler is None:
                raise ValueError(
                    f"No ETL registered for HuggingFace dataset id {entry.uri!r}. "
                    f"Register a handler in {__name__}._HUGGINGFACE_DATASET_HANDLERS."
                )
            logger.info("Starting HuggingFace dataset pipeline for %s", entry.uri)
            with tags(*_DATA_TAGS):
                hf_docs = await handler(entry, user_id)
            all_ingested.extend(hf_docs)
            logger.info(
                "HuggingFace dataset pipeline for %s ingested %d documents",
                entry.uri,
                len(hf_docs),
            )
    else:
        logger.info(
            "HuggingFace dataset pipeline skipped: no huggingface_dataset entries configured"
        )

    logger.info("Source ingestion complete. Total ingested: %d", len(all_ingested))

    return all_ingested


@flow(name="data-etl-worker", log_prints=True)
async def data_etl_worker(
    user_id: PydanticObjectId,
    sources: list[Any],
    opik_trace_headers: dict[str, str] | None = None,
) -> list[Document]:
    """Ingest one shard of the configured sources.

    Without ``opik_trace_headers`` the run starts its own trace.

    Raises:
        PartialIngestError: Items failed. It is raised after all sources ran,
            and the **Coordinator** reads the count from its message.
    """

    configure_opik()
    try:
        with span(
            "data-etl-worker",
            tags=_DATA_TAGS,
            trace_headers=opik_trace_headers,
            metadata=_DATA_METADATA,
        ):
            await init_mongodb(
                settings.mongo.mongo_uri.get_secret_value(),
                settings.mongo.mongo_initdb_database,
            )

            headers = get_distributed_trace_headers()
            typed_sources = _coerce_sources(sources)
            with track_item_failures() as tally:
                ingested = await offline_ingest_batch(
                    typed_sources, user_id, opik_trace_headers=headers
                )
            if tally.count:
                raise PartialIngestError(item_failures_message(tally))
            return ingested
    finally:
        flush_opik()


_NON_HF_PLATFORMS: list[tuple[str, tuple[type[SourceEntry], ...]]] = [
    ("substack", (SubstackRssSource, SubstackArticleSource)),
    ("youtube", (YouTubeRssSource, YouTubeVideoSource)),
    ("local_file", (LocalFileSource,)),
    ("custom", (WebSource,)),
]


def _partition_sources_by_platform(
    sources: list[SourceEntry],
) -> list[list[SourceEntry]]:
    """Split the sources into shards, one per **Worker** run.

    Each **Platform** gets one shard, except Hugging Face. A Hugging Face entry
    gets one shard per **Window**.
    """

    shards: list[list[SourceEntry]] = []

    for _platform, variant_types in _NON_HF_PLATFORMS:
        bucket = [s for s in sources if isinstance(s, variant_types)]
        if bucket:
            shards.append(bucket)

    for entry in sources:
        if isinstance(entry, HuggingFaceDatasetSource):
            shards.extend([window] for window in arxiv_window_entries(entry))

    return shards


def _get_run_logger() -> logging.Logger:
    """Return the Prefect run logger, or the module logger outside a flow run.

    Unit tests call the helpers outside a flow run and read the logs from
    ``caplog``.
    """

    try:
        return get_run_logger()  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return logger


@dataclass
class DataFanOutStats:
    """Shard counts of one data run.

    A shard that ran to the end but dropped items counts as ``succeeded``.
    ``items_failed`` counts those items. ``failures`` and ``item_failures`` map
    the shard index to the failure message. The **Coordinator** prefixes the
    index with the user id.
    """

    shards_total: int = 0
    succeeded: int = 0
    failed: int = 0
    failures: dict[str, str] = field(default_factory=dict)
    items_failed: int = 0
    item_failures: dict[str, str] = field(default_factory=dict)


async def _fan_out_data(
    *,
    user_id: PydanticObjectId,
    shards: list[list[dict[str, Any]]],
    run_deployment: Any,
    opik_trace_headers: dict[str, str] | None = None,
) -> DataFanOutStats:
    """Dispatch one worker run per shard and isolate the failure of each shard.

    Every worker gets ``opik_trace_headers`` so that the whole run shows as one
    Opik trace.
    """

    log = _get_run_logger()
    stats = DataFanOutStats(shards_total=len(shards))

    if not shards:
        log.info("data fan-out: 0 shards — nothing to do (no-op)")
        return stats

    worker_params: dict[str, Any] = {}
    if opik_trace_headers is not None:
        worker_params["opik_trace_headers"] = opik_trace_headers

    results = await asyncio.gather(
        *[
            run_deployment(
                "data-etl-worker/data-etl-worker",
                parameters={
                    "user_id": str(user_id),
                    "sources": shard,
                    **worker_params,
                },
            )
            for shard in shards
        ],
        return_exceptions=True,
    )

    for idx, result in enumerate(results):
        failure = _shard_failure_reason(result)
        items_failed = parse_items_failed(failure) if failure is not None else None
        if items_failed is not None:
            stats.succeeded += 1
            stats.items_failed += items_failed
            stats.item_failures[str(idx)] = failure
            log.error(
                "data fan-out: shard %d finished with %d failed item(s): %s",
                idx,
                items_failed,
                failure,
            )
            continue
        if failure is not None:
            stats.failed += 1
            stats.failures[str(idx)] = failure
            log.error(
                "data fan-out: shard %d FAILED (isolated): %s",
                idx,
                failure,
                exc_info=result if isinstance(result, BaseException) else None,
            )
            continue
        stats.succeeded += 1

    log.info(
        "data fan-out: shards_total=%d succeeded=%d failed=%d items_failed=%d "
        "(NO indexing)",
        stats.shards_total,
        stats.succeeded,
        stats.failed,
        stats.items_failed,
    )

    return stats


async def resolve_target_user_ids(
    user_id: PydanticObjectId | None,
) -> list[PydanticObjectId]:
    if user_id is not None:
        return [user_id]

    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = client[settings.mongo.mongo_initdb_database]
    return await select_active_user_ids(database=database)


def _resolve_source_set(
    source_files: list[str] | None,
    sources: list[dict[str, Any]] | None,
) -> list[SourceEntry]:
    """Return the sources of the files and the inline ones, or the default set.

    The default set is a cached list that other modules share. Do not mutate it.
    """

    if source_files is None and sources is None:
        return default_configured_sources()

    resolved: list[SourceEntry] = []
    if source_files is not None:
        resolved.extend(load_sources(list(source_files)))
    if sources is not None:
        resolved.extend(_SOURCES_ADAPTER.validate_python(sources))
    return resolved


@flow(name="data-etl-coordinator", log_prints=True)
async def data_etl_coordinator(
    user_id: PydanticObjectId | None = None,
    source_files: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
) -> DataFanOutStats:
    """Split the sources into shards and dispatch one **Worker** run per shard.

    ``source_files`` and ``sources`` add up. Without either, the run ingests the
    default configured sources. Without ``user_id``, it ingests them for every
    active user, as the nightly schedule does. Users run one after the other to
    limit the load to the worker runs of one user.

    The stats only record failures. ``offline_pipeline`` turns them into a failed
    run.
    """

    configure_opik()
    try:
        with span("data-etl-coordinator", tags=_DATA_TAGS, metadata=_DATA_METADATA):
            resolved_sources = _resolve_source_set(source_files, sources)
            if not resolved_sources:
                logger.info(
                    "data fan-out: empty resolved source set "
                    "(source_files=%s, inline sources=%s) — nothing to do "
                    "(no child runs, no index run)",
                    source_files,
                    "set" if sources else "unset",
                )
                return DataFanOutStats(shards_total=0)

            typed_shards = _partition_sources_by_platform(resolved_sources)
            shards = [[e.model_dump() for e in shard] for shard in typed_shards]

            user_ids = await resolve_target_user_ids(user_id)
            if not user_ids:
                logger.info(
                    "data fan-out: no target users (scheduled all-users run found "
                    "no active users) — nothing to do"
                )
                return DataFanOutStats(shards_total=0)

            logger.info(
                "data fan-out: grouped %d source(s) into %d Platform/Window shard(s) "
                "for %d tenant(s)",
                len(resolved_sources),
                len(shards),
                len(user_ids),
            )

            headers = get_distributed_trace_headers()
            aggregate = DataFanOutStats()
            for uid in user_ids:
                stats = await _fan_out_data(
                    user_id=uid,
                    shards=shards,
                    run_deployment=run_deployment,
                    opik_trace_headers=headers,
                )
                aggregate.shards_total += stats.shards_total
                aggregate.succeeded += stats.succeeded
                aggregate.failed += stats.failed
                aggregate.items_failed += stats.items_failed
                for shard_idx, message in stats.failures.items():
                    aggregate.failures[f"{uid}:{shard_idx}"] = message
                for shard_idx, message in stats.item_failures.items():
                    aggregate.item_failures[f"{uid}:{shard_idx}"] = message
            return aggregate
    finally:
        flush_opik()
