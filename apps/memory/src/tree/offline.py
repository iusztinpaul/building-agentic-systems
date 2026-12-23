"""Batch ingestion over every **Offline phase**, the counterpart of :mod:`tree.online`."""

import logging
from dataclasses import asdict
from typing import Any

from beanie import PydanticObjectId
from prefect import flow, get_run_logger, tags
from prefect.deployments import run_deployment
from prefect.exceptions import ObjectNotFound
from prefect.utilities.urls import url_for

from tree.config.settings import settings
from tree.config.sources import build_uri_sources
from tree.data.offline_pipeline import data_etl_coordinator, resolve_target_user_ids
from tree.db import init_mongodb
from tree.entities.documents import Document, clean_source_uri
from tree.flow_runs import PartialIngestError, flow_run_status
from tree.memory.pipeline import (
    ClusteringStats,
    memory_clustering,
    memory_extract_etl_coordinator,
    memory_indexing,
)
from tree.config.constants import (
    TAGS_CLUSTERING,
    TAGS_DATA_OFFLINE,
    TAGS_EXTRACTION,
    TAGS_INDEXING,
    TAG_DATA_PIPELINE,
    TAG_MEMORY_PIPELINE,
    TAG_OFFLINE,
)
from tree.observability import (
    configure_opik,
    flush_opik,
    span,
)

logger = logging.getLogger(__name__)

TAGS_OFFLINE_PIPELINE = [TAG_DATA_PIPELINE, TAG_MEMORY_PIPELINE, TAG_OFFLINE]


def _get_run_logger() -> logging.Logger:
    """Return the Prefect run logger, or the module logger outside a flow run.

    ``tree.cli.wait_for_flow_run`` streams only the logs that Prefect stores for
    the parent run, and only the run logger writes there.
    """

    try:
        return get_run_logger()  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return logger


def _validate_single_tenant_scope(
    document_ids: list[str] | None,
    source_uris: list[str] | None,
    user_id: PydanticObjectId | None,
) -> None:
    """Reject ``document_ids`` or ``source_uris`` without a ``user_id``.

    Without a ``user_id`` the run covers every active user, and several users can
    have the same ``source_uri``. The dispatcher checks this too, because an error
    inside the flow shows only in the flow run.
    """

    if user_id is not None:
        return
    if document_ids:
        raise ValueError("document_ids is single-tenant — pass user_id too.")
    if source_uris:
        raise ValueError("source_uris is single-tenant — pass user_id too.")


async def _resolve_source_uris(
    user_id: PydanticObjectId, source_uris: list[str]
) -> list[str]:
    """Return the ids of the user's documents with these URIs, in the given order.

    The documents must already be ingested. An unknown URI raises, because an empty
    selection would make a broken retry look successful. The URIs are cleaned, so a
    pasted link with tracking parameters still matches.
    """

    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    clean_uris = [clean_source_uri(uri) for uri in source_uris]
    documents = await Document.find(
        {"user_id": user_id, "source_uri": {"$in": clean_uris}}
    ).to_list()
    ids_by_uri: dict[str, str] = {
        document.source_uri: str(document.id) for document in documents
    }
    resolved: list[str] = []
    for uri, clean_uri in zip(source_uris, clean_uris, strict=True):
        if clean_uri not in ids_by_uri:
            raise ValueError(f"No document for source_uri {uri} (user {user_id})")
        resolved.append(ids_by_uri[clean_uri])
    return resolved


def _log_clustering_outcome(
    log: logging.Logger, user_id: PydanticObjectId, stats: ClusteringStats
) -> None:
    """Log the outcome of one user's clustering, because a skipped run also completes."""

    if stats.up_to_date:
        log.info(
            "clustering UP TO DATE: user_id=%s reason=%s",
            user_id,
            stats.skipped_reason,
        )
        return
    if stats.skipped_reason:
        log.warning(
            "clustering SKIPPED: user_id=%s reason=%s", user_id, stats.skipped_reason
        )
        return
    log.info(
        "clustering: user_id=%s run_id=%s clusters=%d clustered=%d noise=%d",
        user_id,
        stats.run_id,
        stats.clusters,
        stats.clustered,
        stats.noise,
    )


def _shard_label(key: str) -> str:
    """Format the ``"<user_id>:<shard>"`` key of the data coordinator."""

    user, _, shard = key.rpartition(":")
    return f"user={user} shard={shard}"


def _partial_ingest_failures(result: dict[str, Any]) -> list[str]:
    """Describe every isolated failure in an ``offline_pipeline`` result.

    A skipped clustering and a phase without work are not failures.
    """

    failures: list[str] = []
    data = result["data"]
    if data is not None:
        if data["failed"]:
            details = "; ".join(
                f"{_shard_label(key)}: {message}"
                for key, message in data["failures"].items()
            )
            failures.append(
                f"data {data['failed']}/{data['shards_total']} shards failed "
                f"({details})"
            )
        if data["items_failed"]:
            details = "; ".join(
                f"{_shard_label(key)}: {message}"
                for key, message in data["item_failures"].items()
            )
            failures.append(f"data {data['items_failed']} items failed ({details})")

    for uid, stats in result["extraction"].items():
        if "error" in stats:
            failures.append(f"extraction user={uid} failed ({stats['error']})")
        elif stats["failed"]:
            details = "; ".join(
                f"shard={shard}: {message}"
                for shard, message in stats["failures"].items()
            )
            failures.append(
                f"extraction user={uid} {stats['failed']}/{stats['shards_total']} "
                f"shards failed ({details})"
            )

    for phase in ("indexing", "clustering"):
        for uid, stats in result[phase].items():
            if "error" in stats:
                failures.append(f"{phase} user={uid} failed ({stats['error']})")

    return failures


@flow(name="offline-pipeline", log_prints=True)
async def offline_pipeline(
    user_id: PydanticObjectId | None = None,
    source_files: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
    run_data: bool = True,
    run_extraction: bool = True,
    run_indexing: bool = True,
    run_clustering: bool = False,
    document_ids: list[str] | None = None,
    source_uris: list[str] | None = None,
) -> dict[str, Any]:
    """Run the data, extraction, indexing and clustering phases in sequence.

    The run covers ``user_id``, or every active user when it is ``None``. Each phase
    finishes for all users before the next one starts, because indexing embeds the
    rows that extraction wrote and clustering reads those embeddings.

    Extraction takes every pending document of a user. ``document_ids`` and
    ``source_uris`` narrow it to their union.

    A failure of one shard or user does not stop the others. After the last phase
    the run raises :class:`~tree.flow_runs.PartialIngestError`, so a partial ingest
    never ends as Completed.
    """

    _validate_single_tenant_scope(document_ids, source_uris, user_id)
    log = _get_run_logger()
    if not run_data and not run_extraction and not run_indexing and not run_clustering:
        log.info(
            "offline-pipeline: all phases disabled (run_data=False, "
            "run_extraction=False, run_indexing=False, run_clustering=False) "
            "— nothing to do"
        )
        return {"data": None, "extraction": {}, "indexing": {}, "clustering": {}}

    extraction_document_ids = document_ids
    if source_uris:
        resolved = await _resolve_source_uris(user_id, source_uris)
        extraction_document_ids = list(
            dict.fromkeys([*(document_ids or []), *resolved])
        )
        log.info(
            "offline-pipeline: resolved %d source_uris to %d document_ids",
            len(source_uris),
            len(resolved),
        )

    configure_opik()
    try:
        with span("offline-pipeline", tags=TAGS_OFFLINE_PIPELINE):
            with tags(*TAGS_DATA_OFFLINE):
                data_stats = (
                    await data_etl_coordinator(
                        user_id=user_id, source_files=source_files, sources=sources
                    )
                    if run_data
                    else None
                )
            if data_stats is not None:
                log.info(
                    "data: shards=%d succeeded=%d failed=%d items_failed=%d",
                    data_stats.shards_total,
                    data_stats.succeeded,
                    data_stats.failed,
                    data_stats.items_failed,
                )

            target_user_ids = (
                await resolve_target_user_ids(user_id)
                if (run_extraction or run_indexing or run_clustering)
                else []
            )

            extraction: dict[str, Any] = {}
            if run_extraction:
                for uid in target_user_ids:
                    try:
                        with tags(*TAGS_EXTRACTION):
                            stats = await memory_extract_etl_coordinator(
                                uid,
                                document_ids=extraction_document_ids,
                            )
                        extraction[str(uid)] = asdict(stats)
                        log.info(
                            "extraction: user_id=%s shards=%d succeeded=%d failed=%d",
                            uid,
                            stats.shards_total,
                            stats.succeeded,
                            stats.failed,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.exception(
                            "offline-pipeline: extraction failed for user %s", uid
                        )
                        extraction[str(uid)] = {"error": str(exc)}

            indexing: dict[str, Any] = {}
            if run_indexing:
                for uid in target_user_ids:
                    try:
                        with tags(*TAGS_INDEXING):
                            embedded = await memory_indexing(user_id=uid)
                        indexing[str(uid)] = {"embedded": embedded}
                        log.info("indexing: user_id=%s embedded=%d", uid, embedded)
                    except Exception as exc:  # noqa: BLE001
                        log.exception(
                            "offline-pipeline: indexing failed for user %s", uid
                        )
                        indexing[str(uid)] = {"error": str(exc)}

            clustering: dict[str, Any] = {}
            if run_clustering:
                for uid in target_user_ids:
                    try:
                        with tags(*TAGS_CLUSTERING):
                            stats = await memory_clustering(user_id=uid)
                        clustering[str(uid)] = stats.model_dump()
                        _log_clustering_outcome(log, uid, stats)
                    except Exception as exc:  # noqa: BLE001
                        log.exception(
                            "offline-pipeline: clustering failed for user %s", uid
                        )
                        clustering[str(uid)] = {"error": str(exc)}

            result = {
                "data": asdict(data_stats) if data_stats is not None else None,
                "extraction": extraction,
                "indexing": indexing,
                "clustering": clustering,
            }
            failures = _partial_ingest_failures(result)
            if failures:
                raise PartialIngestError(
                    "offline-pipeline finished with failures: " + "; ".join(failures)
                )
            return result
    finally:
        flush_opik()


async def dispatch_offline_pipeline(
    user_id: PydanticObjectId | None = None,
    source_files: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
    run_data: bool = True,
    run_extraction: bool = True,
    run_indexing: bool = True,
    run_clustering: bool = False,
    document_ids: list[str] | None = None,
    source_uris: list[str] | None = None,
) -> dict[str, Any]:
    """Submit the offline run and return its id and state without waiting.

    The arguments are those of :func:`offline_pipeline`. An unknown ``source_uris``
    entry fails the flow run and not this call, because resolving it needs a
    database read.
    """

    _validate_single_tenant_scope(document_ids, source_uris, user_id)

    parameters: dict[str, Any] = {
        "user_id": str(user_id) if user_id is not None else None,
        "source_files": source_files,
        "sources": sources,
        "run_data": run_data,
        "run_extraction": run_extraction,
        "run_indexing": run_indexing,
        "run_clustering": run_clustering,
        "document_ids": document_ids,
        "source_uris": source_uris,
    }
    flow_run = await run_deployment(
        "offline-pipeline/offline-pipeline", parameters=parameters, timeout=0
    )
    return {"status": flow_run_status(flow_run), "flow_run_id": str(flow_run.id)}


async def trigger_url_batch_ingest(
    urls: list[str], user_id: PydanticObjectId
) -> dict[str, str | None]:
    """Store ``urls`` as documents of ``user_id`` with a data-only offline run.

    It reuses the ``offline-pipeline`` deployment because Prefect's free tier has
    no slot for another one. Extraction and indexing stay off, because extraction
    would cover every pending document of the user and not only these URLs.
    ``tracking_url`` is ``None`` when Prefect cannot derive a UI link.
    """

    if not urls:
        raise ValueError("urls must not be empty")

    sources = build_uri_sources([(url, None) for url in urls])
    try:
        run = await dispatch_offline_pipeline(
            user_id=user_id,
            sources=[source.model_dump() for source in sources],
            run_extraction=False,
            run_indexing=False,
        )
    except ObjectNotFound as exc:
        raise RuntimeError(
            "The 'offline-pipeline/offline-pipeline' deployment is not registered "
            "on the Prefect API — run `make memory-serve-workflows` (local) or "
            "deploy it, then retry."
        ) from exc

    flow_run_id = run["flow_run_id"]
    return {
        "flow_run_id": flow_run_id,
        "tracking_url": url_for("flow-run", obj_id=flow_run_id),
    }
