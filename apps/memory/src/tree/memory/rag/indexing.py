"""Embedding backfill, **Embedding reset** and search indexes of ``memory``."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId
from pymongo import AsyncMongoClient, UpdateOne
from pymongo.errors import OperationFailure

from tree.entities.memory import (
    MEMORY_COLLECTION,
    STORED_VECTOR_QUERY,
    to_stored_vector,
)
from tree.entities.ontology import LLM_EXTRACTABLE_NODE_TYPES
from tree.config.app_config import MemoryMode, app_config
from tree.memory.rag.embedding_text import embed_texts, entity_embedding_text
from tree.memory.rag.embedding import child_embedding_text
from tree.models.base import BaseEmbeddingModel

logger = logging.getLogger(__name__)

VECTOR_INDEX_NAME = "vector_index"
TEXT_SEARCH_INDEX_NAME = "text_search_index"

_LEGACY_TEXT_INDEX_NAME = "text_index"
_INDEX_NOT_FOUND = 27

_SEARCH_INDEX_READY_TIMEOUT_S = 300
_SEARCH_INDEX_POLL_S = 5


async def embed_nodes(
    client: AsyncMongoClient,
    database: str,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId,
) -> int:
    """Embed the user's rows that lack a vector, and return how many were embedded."""

    db = client[database]
    collection = db[MEMORY_COLLECTION]

    docs = await collection.find(_backfill_filter(user_id)).to_list()

    embedded_count = await _embed_batch(collection, docs, embedding_model)

    skipped = len(docs) - embedded_count
    skipped_note = f" ({skipped} skipped, will retry)" if skipped else ""
    logger.info(
        "Embedded %d nodes in %s%s", embedded_count, MEMORY_COLLECTION, skipped_note
    )
    return embedded_count


def _embeddable_row_clause(mode: MemoryMode) -> list[dict[str, Any]]:
    """Return the ``$or`` clause for the rows that carry a vector in ``mode``.

    The backfill and the **Embedding reset** share it, so that the reset never
    removes a vector that the backfill does not rebuild. Documents and parents
    are left out, because a vector would bring them into ``$vectorSearch``
    results.
    """

    clause: list[dict[str, Any]] = [{"type": "chunk", "subtype": "child"}]
    if mode == "graphrag":
        clause.append(
            {"type": {"$in": sorted(t.value for t in LLM_EXTRACTABLE_NODE_TYPES)}}
        )
    return clause


def _backfill_filter(user_id: PydanticObjectId) -> dict[str, Any]:
    """Match the rows to embed. ``None`` also matches an absent field."""

    return {
        "user_id": user_id,
        "kind": "node",
        "embedding": None,
        "$or": _embeddable_row_clause(app_config.memory.mode),
    }


def node_embedding_text(node: dict[str, Any]) -> str:
    """Return the text that a row is embedded on, equal to the inline writers' text."""

    properties = node.get("properties") or {}
    if node.get("type") == "chunk" and node.get("subtype") == "child":
        return child_embedding_text(
            title=properties.get("title"),
            heading_path=properties.get("heading_path") or [],
            content=properties.get("content") or "",
        )
    return entity_embedding_text(node)


async def _embed_batch(
    collection: Any,
    docs: list[dict[str, Any]],
    embedding_model: BaseEmbeddingModel,
) -> int:
    """Embed the rows, store their vectors and return how many were stored.

    The **Embedding role** must be ``document``, as for the inline writers.
    Otherwise the two sets of vectors are not comparable. A rejected input has an
    empty vector. Its row stays without one, so that the next run retries it.
    """

    vectors = await embed_texts(
        [node_embedding_text(doc) for doc in docs],
        embedding_model,
        input_type="document",
    )

    ops = [
        UpdateOne(
            {"_id": doc["_id"]}, {"$set": {"embedding": to_stored_vector(vector)}}
        )
        for doc, vector in zip(docs, vectors, strict=True)
        if vector
    ]
    if ops:
        await collection.bulk_write(ops)

    return len(ops)


def _reset_filter(user_id: PydanticObjectId) -> dict[str, Any]:
    """Match the eligible rows that have a vector, unlike :func:`_backfill_filter`."""

    return {
        "user_id": user_id,
        "kind": "node",
        "embedding": STORED_VECTOR_QUERY,
        "$or": _embeddable_row_clause(app_config.memory.mode),
    }


async def reset_embeddings(
    client: AsyncMongoClient,
    database: str,
    user_id: PydanticObjectId,
    *,
    dry_run: bool = False,
) -> int:
    """Run the **Embedding reset** for one user and return the number of rows matched.

    Run it after a change of the embedding model or of the **Embedding role**
    rule. Old vectors are not comparable with new ones, and rows carry no model
    stamp.

    The ids are read first, because the first write makes the rows stop matching
    the filter. ``distinct`` is not used, because its result must fit in one
    16 MB document. ``viz`` is cleared so that the **Embedding map** warns
    instead of drawing old coordinates. The next **Clustering run** replaces the
    ``memory_clusters`` rows.
    """

    collection = client[database][MEMORY_COLLECTION]

    reset_filter = _reset_filter(user_id)
    ids = [
        row["_id"] for row in await collection.find(reset_filter, {"_id": 1}).to_list()
    ]
    child_ids = [
        row["_id"]
        for row in await collection.find(
            {**reset_filter, "type": "chunk", "subtype": "child"}, {"_id": 1}
        ).to_list()
    ]

    logger.info(
        "Embedding reset: user=%s database=%s rows=%d (children=%d) dry_run=%s",
        user_id,
        database,
        len(ids),
        len(child_ids),
        dry_run,
    )

    if dry_run or not ids:
        return len(ids)

    await collection.update_many(
        {"_id": {"$in": ids}},
        {"$unset": {"embedding": ""}, "$set": {"updated_at": datetime.now(UTC)}},
    )
    if child_ids:
        await collection.update_many(
            {"_id": {"$in": child_ids}},
            {"$set": {"cluster_id": None, "viz": None}},
        )

    return len(ids)


_VECTOR_INDEX_FILTER_PATHS: tuple[str, ...] = (
    "user_id",
    "kind",
    "type",
    "subtype",
    "merged_into",
)


async def ensure_indexes(
    client: AsyncMongoClient,
    database: str,
    *,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId | None = None,
) -> None:
    """Create or update both mongot indexes, and drop the old classic text index.

    Beanie manages the classic indexes, but it cannot create mongot indexes or
    drop any index. An update happens in place, because the previous definition
    keeps serving queries while mongot builds the new one. ``user_id`` is only
    logged, because the indexes cover every tenant.
    """

    trigger = f"tenant user_id={user_id}" if user_id is not None else "server boot"
    logger.info(
        "Ensuring indexes on %s (triggered by %s; indexes themselves are global "
        "to the collection)",
        MEMORY_COLLECTION,
        trigger,
    )

    db = client[database]
    collection = db[MEMORY_COLLECTION]

    target_dimensions = embedding_model.dimensions

    await _ensure_vector_index(collection, target_dimensions)
    await _ensure_text_search_index(collection)
    await _drop_legacy_text_index(collection)


async def _drop_legacy_text_index(collection: Any) -> None:
    """Drop the classic ``$text`` index when the collection still has it.

    A concurrent run can drop it first, so ``IndexNotFound`` is ignored. Other
    errors propagate, because an index that nothing reads slows every write.
    """

    if _LEGACY_TEXT_INDEX_NAME not in await collection.index_information():
        logger.debug("No legacy $text index '%s' to drop", _LEGACY_TEXT_INDEX_NAME)
        return

    try:
        await collection.drop_index(_LEGACY_TEXT_INDEX_NAME)
    except OperationFailure as exc:
        if exc.code != _INDEX_NOT_FOUND:
            raise
        logger.debug(
            "Legacy $text index '%s' already dropped by a concurrent ensure_indexes",
            _LEGACY_TEXT_INDEX_NAME,
        )
        return
    logger.info(
        "Dropped legacy $text index '%s' (replaced by '%s', ADR-015)",
        _LEGACY_TEXT_INDEX_NAME,
        TEXT_SEARCH_INDEX_NAME,
    )


def _build_vector_index_definition(dimensions: int) -> dict[str, Any]:
    fields: list[dict[str, Any]] = [
        {
            "type": "vector",
            "path": "embedding",
            "numDimensions": dimensions,
            "similarity": "cosine",
        }
    ]
    for path in _VECTOR_INDEX_FILTER_PATHS:
        fields.append({"type": "filter", "path": path})
    return {"fields": fields}


def _extract_existing_vector_index_dimensions(
    existing: dict[str, Any],
) -> int | None:
    """Read ``numDimensions`` from a ``list_search_indexes`` entry."""

    existing_fields = (
        existing.get("latestDefinition", {}).get("fields")
        or existing.get("definition", {}).get("fields")
        or []
    )
    for field in existing_fields:
        if field.get("type") == "vector" and "numDimensions" in field:
            try:
                return int(field["numDimensions"])
            except TypeError, ValueError:
                return None
    return None


def _extract_existing_vector_index_filter_paths(
    existing: dict[str, Any],
) -> set[str]:
    """Read the filter paths from a ``list_search_indexes`` entry."""

    existing_fields = (
        existing.get("latestDefinition", {}).get("fields")
        or existing.get("definition", {}).get("fields")
        or []
    )
    return {
        field["path"]
        for field in existing_fields
        if field.get("type") == "filter" and field.get("path")
    }


async def _ensure_vector_index(collection: Any, target_dimensions: int) -> None:
    required_definition = _build_vector_index_definition(target_dimensions)

    cursor = await collection.list_search_indexes()
    existing_indexes = {idx["name"]: idx async for idx in cursor}

    if VECTOR_INDEX_NAME in existing_indexes:
        existing = existing_indexes[VECTOR_INDEX_NAME]
        existing_dimensions = _extract_existing_vector_index_dimensions(existing)
        existing_filter_paths = _extract_existing_vector_index_filter_paths(existing)

        dimension_mismatch = (
            existing_dimensions is not None and existing_dimensions != target_dimensions
        )
        filters_complete = set(_VECTOR_INDEX_FILTER_PATHS).issubset(
            existing_filter_paths
        )

        if not dimension_mismatch and filters_complete:
            logger.info(
                "Vector search index '%s' already up-to-date "
                "(dimensions=%s, filters=%s)",
                VECTOR_INDEX_NAME,
                existing_dimensions,
                sorted(existing_filter_paths),
            )
            return

        if dimension_mismatch:
            logger.warning(
                "Vector search index '%s' dimension mismatch: "
                "existing=%d, target=%d. Updating in place.",
                VECTOR_INDEX_NAME,
                existing_dimensions,
                target_dimensions,
            )
        else:
            logger.info(
                "Vector search index '%s' missing filter paths "
                "(have=%s, want=%s) — updating in place",
                VECTOR_INDEX_NAME,
                sorted(existing_filter_paths),
                sorted(_VECTOR_INDEX_FILTER_PATHS),
            )

        await collection.update_search_index(VECTOR_INDEX_NAME, required_definition)
    else:
        await _create_search_index(
            collection,
            {
                "name": VECTOR_INDEX_NAME,
                "type": "vectorSearch",
                "definition": required_definition,
            },
        )

    await _wait_for_search_index_ready(collection, VECTOR_INDEX_NAME)


TEXT_INDEX_TEXT_PATHS: tuple[str, ...] = (
    "name",
    "aliases",
    "properties.content",
    "properties.aliases",
)

_TEXT_INDEX_ANALYZER = "lucene.english"

TEXT_INDEX_FILTER_PATHS: dict[str, str] = {
    "user_id": "objectId",
    "kind": "token",
    "type": "token",
    "subtype": "token",
}


def _build_text_search_index_definition() -> dict[str, Any]:
    """Build the static mappings of the **Text search index**.

    A nested path needs ``document`` fields, because a dotted key would name a
    field literally called ``properties.content``.
    """

    fields: dict[str, Any] = {}
    for path in TEXT_INDEX_TEXT_PATHS:
        _set_static_mapping(
            fields, path, {"type": "string", "analyzer": _TEXT_INDEX_ANALYZER}
        )
    for path, field_type in TEXT_INDEX_FILTER_PATHS.items():
        _set_static_mapping(fields, path, {"type": field_type})
    return {"mappings": {"dynamic": False, "fields": fields}}


def _set_static_mapping(
    fields: dict[str, Any], dotted_path: str, mapping: dict[str, Any]
) -> None:
    head, _, rest = dotted_path.partition(".")
    if not rest:
        fields[head] = mapping
        return
    parent = fields.setdefault(head, {"type": "document", "fields": {}})
    _set_static_mapping(parent["fields"], rest, mapping)


def _existing_text_index_mappings(existing: dict[str, Any]) -> dict[str, Any]:
    """Read the mappings from a ``list_search_indexes`` entry."""

    return (
        existing.get("latestDefinition", {}).get("mappings")
        or existing.get("definition", {}).get("mappings")
        or {}
    )


def _extract_text_index_field_types(
    existing: dict[str, Any],
) -> dict[str, tuple[str, str | None]]:
    """Flatten the mappings of a live entry to ``dotted path → (type, analyzer)``.

    The other keys are dropped, because mongot echoes defaults such as
    ``indexOptions`` and ``norms`` that would read as drift.
    """

    flat: dict[str, tuple[str, str | None]] = {}

    def _walk(fields: dict[str, Any], prefix: str) -> None:
        for name, mapping in fields.items():
            path = f"{prefix}{name}"
            if mapping.get("type") == "document":
                _walk(mapping.get("fields") or {}, f"{path}.")
            else:
                flat[path] = (mapping.get("type"), mapping.get("analyzer"))

    _walk(_existing_text_index_mappings(existing).get("fields") or {}, "")
    return flat


def _text_search_index_drift(
    existing: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(have, want)`` for the declared settings that the live index lacks.

    Extra live paths are not drift. An absent ``dynamic`` counts as ``False``.
    """

    have: dict[str, Any] = {}
    want: dict[str, Any] = {}

    dynamic = _existing_text_index_mappings(existing).get("dynamic", False)
    if dynamic is not False:
        have["dynamic"], want["dynamic"] = dynamic, False

    live = _extract_text_index_field_types(existing)
    for path in TEXT_INDEX_TEXT_PATHS:
        declared = ("string", _TEXT_INDEX_ANALYZER)
        if live.get(path) != declared:
            have[path], want[path] = live.get(path), declared
    for path, field_type in TEXT_INDEX_FILTER_PATHS.items():
        live_type = live[path][0] if path in live else None
        if live_type != field_type:
            have[path], want[path] = live_type, field_type

    return have, want


async def _ensure_text_search_index(collection: Any) -> None:
    cursor = await collection.list_search_indexes()
    existing_indexes = {idx["name"]: idx async for idx in cursor}

    if TEXT_SEARCH_INDEX_NAME in existing_indexes:
        have, want = _text_search_index_drift(existing_indexes[TEXT_SEARCH_INDEX_NAME])
        if not want:
            logger.info(
                "Search index '%s' already up-to-date (analyzer=%s, text paths=%s, "
                "filter paths=%s)",
                TEXT_SEARCH_INDEX_NAME,
                _TEXT_INDEX_ANALYZER,
                list(TEXT_INDEX_TEXT_PATHS),
                TEXT_INDEX_FILTER_PATHS,
            )
            return

        logger.warning(
            "Search index '%s' definition drift (have=%s, want=%s) — updating in place",
            TEXT_SEARCH_INDEX_NAME,
            have,
            want,
        )
        await collection.update_search_index(
            TEXT_SEARCH_INDEX_NAME, _build_text_search_index_definition()
        )
    else:
        await _create_search_index(
            collection,
            {
                "name": TEXT_SEARCH_INDEX_NAME,
                "type": "search",
                "definition": _build_text_search_index_definition(),
            },
        )

    await _wait_for_search_index_ready(collection, TEXT_SEARCH_INDEX_NAME)


async def _create_search_index(collection: Any, model: dict[str, Any]) -> None:
    """Create a mongot index, and explain the Atlas M0 index cap when it is hit."""

    name = model["name"]
    logger.info("Creating search index '%s' (type=%s)...", name, model["type"])
    try:
        await collection.create_search_index(model=model)
    except Exception as exc:
        message = str(exc)
        if (
            "MAXIMUM_INDEXES_FOR_TENANT_EXCEEDED" not in message
            and "maximum number of fts indexes" not in message.lower()
        ):
            raise
        raise RuntimeError(
            f"Could not create search index '{name}': Atlas M0 allows 3 search "
            f"indexes per cluster (search + vectorSearch together) and Tree "
            f"needs two, '{VECTOR_INDEX_NAME}' and '{TEXT_SEARCH_INDEX_NAME}'. "
            f"A MAXIMUM_INDEXES_FOR_TENANT_EXCEEDED cause means a stray index: "
            f"drop the stray index in Atlas → Search & Vector Search and re-run "
            f"`make memory-run-indexing-pipeline`. Driver error: {exc}"
        ) from exc


def index_entry_is_queryable(entry: dict[str, Any]) -> bool | None:
    """Tell whether a ``$listSearchIndexes`` entry can serve queries.

    ``None`` means that the deployment does not report readiness, as with the
    local mongot. Read it as ready. ``None`` is falsy, so test for it before any
    truthiness test. Otherwise every local indexing run waits for the full
    timeout.
    """

    queryable = entry.get("queryable")
    status = entry.get("status")

    if queryable is None and status is None:
        return None
    if queryable is not None:
        return queryable is True
    return status == "READY"


def _serves_latest_definition(entry: dict[str, Any]) -> bool:
    """Tell whether every host serves the latest definition of the index.

    ``status`` is not enough, because the first poll after an update can still
    read ``READY`` from the old definition. An entry without version info
    passes. The fields are described at
    https://www.mongodb.com/docs/manual/reference/operator/aggregation/listSearchIndexes/
    """

    latest = (entry.get("latestDefinitionVersion") or {}).get("version")
    if latest is None:
        return True
    return all(
        ((detail.get("mainIndex") or {}).get("definitionVersion") or {}).get("version")
        == latest
        for detail in entry.get("statusDetail") or []
    )


async def _wait_for_search_index_ready(collection: Any, index_name: str) -> None:
    """Poll until the index serves its latest definition.

    ``queryable`` alone is not enough, because the previous definition keeps
    serving while the new one builds. ``FAILED`` is checked first, because a
    failed index can still be queryable on its previous definition. A timeout
    only warns, because the index is slow and not broken. Until it is ready,
    search uses the previous definition or reports the leg as unavailable.
    """

    logger.info(
        "Waiting for search index '%s' to be ready (up to %d s)...",
        index_name,
        _SEARCH_INDEX_READY_TIMEOUT_S,
    )

    last_status: str | None = None
    for _ in range(_SEARCH_INDEX_READY_TIMEOUT_S // _SEARCH_INDEX_POLL_S):
        cursor = await collection.list_search_indexes(index_name)
        entries = await cursor.to_list()

        if entries:
            entry = entries[0]
            last_status = entry.get("status")

            if last_status == "FAILED":
                raise RuntimeError(
                    f"Search index '{index_name}' build failed (status=FAILED)"
                )

            queryable = index_entry_is_queryable(entry)
            if queryable is None:
                logger.info(
                    "Search index '%s' reports neither 'status' nor 'queryable' "
                    "(local mongot); treating it as ready",
                    index_name,
                )
                return
            if queryable and _serves_latest_definition(entry):
                logger.info(
                    "Search index '%s' ready (status=%s)", index_name, last_status
                )
                return

        logger.debug(
            "Search index '%s' not serving its latest definition yet (status=%s); "
            "polling again in %d s",
            index_name,
            last_status,
            _SEARCH_INDEX_POLL_S,
        )
        await asyncio.sleep(_SEARCH_INDEX_POLL_S)

    logger.warning(
        "Search index '%s' not serving its latest definition after %d s (last "
        "status=%s); retrieval keeps the previous definition, or reports the "
        "search unavailable when there is none, until it does",
        index_name,
        _SEARCH_INDEX_READY_TIMEOUT_S,
        last_status,
    )


async def assert_settings_match_live_vector_index(
    client: AsyncMongoClient,
    database: str,
) -> None:
    """Raise when the configured embedding dimension differs from the live index.

    A mismatch silently corrupts every vector write. Only
    ``models.search_embedding`` is checked, because resolution vectors are never
    stored.
    """

    expected_dim = app_config.models.search_embedding.dimensions

    collection = client[database][MEMORY_COLLECTION]
    cursor = await collection.list_search_indexes()
    indexes: list[dict[str, Any]] = [idx async for idx in cursor]

    live: dict[str, Any] | None = next(
        (idx for idx in indexes if idx.get("name") == VECTOR_INDEX_NAME),
        None,
    )
    if live is None:
        raise RuntimeError(
            f"vector_index not found in database '{database}'; expected an "
            f"Atlas Vector Search index named '{VECTOR_INDEX_NAME}' with "
            f"numDimensions={expected_dim}. Run the indexing "
            f"pipeline to bootstrap it."
        )

    live_dimensions = _extract_existing_vector_index_dimensions(live)
    if live_dimensions is None:
        raise RuntimeError(
            f"vector_index '{VECTOR_INDEX_NAME}' in database '{database}' has "
            f"no parseable numDimensions; expected "
            f"app_config.models.search_embedding.dimensions={expected_dim}."
        )

    if live_dimensions != expected_dim:
        raise RuntimeError(
            f"Embedding dimension mismatch: "
            f"app_config.models.search_embedding.dimensions={expected_dim} but "
            f"live vector_index numDimensions={live_dimensions}. Rebuild the "
            f"mongot index (drop + ensure_indexes) so it matches the YAML "
            f"value, or set apps/memory/src/tree/config/default.yaml's "
            f"models.search_embedding.dimensions to {live_dimensions}."
        )
