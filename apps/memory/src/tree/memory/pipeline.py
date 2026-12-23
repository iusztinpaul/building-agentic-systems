"""Prefect tasks and flows for memory extraction, indexing and clustering.

The graph stages run only when ``memory.mode`` is ``graphrag``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import numpy as np
from beanie import PydanticObjectId
from prefect import flow, get_run_logger, task
from prefect.cache_policies import INPUTS, NO_CACHE, TASK_SOURCE
from prefect.deployments import run_deployment
from prefect.runtime import flow_run as prefect_flow_run
from pydantic import BaseModel, Field
from pymongo import AsyncMongoClient, UpdateOne

from tree.config.app_config import ChunkingConfig, ClusteringConfig, load_app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.documents import Document
from tree.entities.extraction_audit import (
    ExtractionDroppedField,
    ExtractionRejection,
    truncate_raw_row,
    truncate_raw_value,
)
from tree.entities.memory import (
    EdgeType,
    ExtractorInfo,
    MEMORY_COLLECTION,
    NodeType,
    build_edge_id,
    build_node_id,
)
from tree.entities.ontology import LLM_EXTRACTABLE_NODE_TYPES
from tree.entities.users import User
from tree.memory.rag.embedding_text import (
    embed_in_batches,
    prospective_entity_embedding_text,
)
from tree.memory.graph.add_entity import add_entity
from tree.memory.graph.extraction import (
    build_structural_entries,
    extract_entities,
    extraction_prompt_identity,
)
from tree.memory.graph.dedup import (
    DeduplicationConfig,
    DeduplicationResult,
    MergeStrategy,
    dedupe_entity,
)
from tree.memory.graph.first_person_resolver import redirect_first_person
from tree.memory.graph.preference_supersession import (
    canonicalize_preference_names,
    resolve_supersessions,
    write_self_has_preference_edges,
)
from tree.memory.graph.sharding import (
    FanOutStats,
    _fan_out_extraction,
    _partition_into_shards,
    _resolve_pending_document_ids,
)
from tree.memory.graph.validation import (
    get_edge_property_schema,
    get_node_property_schemas,
    validate_envelope,
    validate_properties,
)
from tree.memory.rag.chunking import split_document
from tree.memory.rag.cleaning import clean_text
from tree.memory.rag.embedding import child_embedding_text
from tree.memory.rag.indexing import (
    assert_settings_match_live_vector_index,
    embed_nodes,
    ensure_indexes,
)
from tree.memory.rag.types import ParentChunk
from tree.memory.rag.load import (
    build_rag_row_ops,
    child_chunk_name,
    child_row_id,
    document_row_id,
    load_rag_rows,
    parent_chunk_name,
    parent_row_id,
)
from tree.memory.clustering.core import (
    cluster_centroids_2d,
    cluster_sizes,
    noise_count,
    reduce_and_cluster,
)
from tree.memory.clustering.store import (
    ChildEmbeddingRow,
    ClusterWriteCounts,
    load_child_embeddings,
    unchanged_run_id,
    write_clustering_run,
)
from tree.memory.clustering.types import (
    ClusteringResult,
    MemoryClusterInfo,
)
from tree.memory.graph.resolution.composite import CompositeResolver
from tree.memory.graph.resolution.types import ResolvedEntity, _normalize
from tree.memory.graph.types import (
    ChunkedDocument,
    DedupDecision,
    DedupMap,
    EmbeddingMap,
    ExtractedEdge,
    ExtractedNode,
    ExtractionResult,
    RawExtraction,
    ResolutionOutput,
    WriteSummary,
    make_entity_key,
    make_type_name_key,
)
from tree.models.base import BaseEmbeddingModel, BaseLLM, EmbeddingRole
from tree.models.get_model import (
    get_embedding_model,
    get_llm,
    get_resolution_embedding_model,
    get_search_embedding_model,
    llm_identity,
    modal_backed_models,
    prewarm_models,
    search_embedding_identity,
)
from tree.config.constants import TAGS_CLUSTERING, TAGS_EXTRACTION, TAGS_INDEXING
from tree.observability import (
    configure_opik,
    flush_opik,
    get_distributed_trace_headers,
    pipeline_metadata,
    span,
    tracked_span,
)

logger = logging.getLogger(__name__)


_EXTRACTION_TAGS = TAGS_EXTRACTION
_EXTRACTION_METADATA = pipeline_metadata("extraction")

_INPUTS_NO_HEADERS = INPUTS - "opik_trace_headers"
_INPUTS_AND_SOURCE_NO_HEADERS = _INPUTS_NO_HEADERS + TASK_SOURCE


def _get_run_logger() -> logging.Logger:
    """Return the Prefect run logger, or the module logger outside a flow run."""

    try:
        return get_run_logger()
    except Exception:  # noqa: BLE001
        return logger


def _unwrap_validation_error(exc: BaseException) -> BaseException:
    """Return the ``ValueError`` of a config validator without Pydantic's wrapper."""

    from pydantic import ValidationError

    if isinstance(exc, ValueError) and not isinstance(exc, ValidationError):
        return exc
    if isinstance(exc, ValidationError):
        for err in exc.errors():
            ctx_err = err.get("ctx", {}).get("error")
            if isinstance(ctx_err, ValueError):
                return ctx_err
            if isinstance(ctx_err, str):
                return ValueError(ctx_err)
        return ValueError(str(exc))
    return exc


def _live_app_config() -> Any:
    """Load the config again, so that env overrides set after import apply."""

    return load_app_config()


def _build_dedup_config() -> DeduplicationConfig:
    cfg = _live_app_config().extraction.dedup
    return DeduplicationConfig(
        enabled=cfg.enabled,
        auto_merge_threshold=cfg.auto_merge_threshold,
        flag_threshold=cfg.flag_threshold,
        use_fuzzy_matching=cfg.use_fuzzy_matching,
        fuzzy_threshold=cfg.fuzzy_threshold,
        max_candidates=cfg.max_candidates,
        match_same_type_only=cfg.match_same_type_only,
        merge_strategy=MergeStrategy(cfg.merge_strategy),
    )


def _build_resolver(embedding_model: BaseEmbeddingModel) -> CompositeResolver:
    cfg = _live_app_config().extraction.resolution
    return CompositeResolver(
        embedding_model,
        fuzzy_threshold=cfg.fuzzy_threshold,
        semantic_threshold=cfg.semantic_threshold,
        type_strict=cfg.type_strict,
        embedding_cache_max_size=cfg.embedding_cache_max_size,
    )


async def _clean_and_chunk(
    document: Document,
    chunking: ChunkingConfig,
    opik_trace_headers: dict[str, str] | None = None,
) -> ChunkedDocument:
    """Clean one document and split it into **Parent chunks**.

    A document without ``content`` falls back to its ``summary``, because
    metadata-only sources store the abstract there. The split must be
    deterministic, because the row ids derive from the chunk positions.

    ``chunking`` is a parameter so that a config change misses the cache. The
    cache key also includes the source of this function, because the result is
    persisted as rows and a cached result from old code would persist old chunks.
    """

    log = _get_run_logger()
    with span(
        "_clean_and_chunk",
        tags=_EXTRACTION_TAGS,
        trace_headers=opik_trace_headers,
    ):
        content = clean_text(document.content or document.summary or "")
        parents = split_document(content, chunking) if content else []
        chunked = ChunkedDocument(
            document_id=str(document.id),
            source_uri=document.source_uri,
            source_type=document.source_type.value,
            title=document.title,
            date=document.date.isoformat() if document.date else None,
            reference_uris=_reference_uris(document),
            parents=parents,
        )
        log.info(
            "clean_and_chunk: doc_id=%s n_parents=%d n_children=%d",
            chunked.document_id,
            len(parents),
            sum(len(parent.children) for parent in parents),
        )
        return chunked


def _reference_uris(document: Document) -> list[str]:
    """Return the source URIs of the references that are already fetched."""

    return [ref.source_uri for ref in document.references if isinstance(ref, Document)]


clean_and_chunk_task = task(
    _clean_and_chunk,
    name="clean-and-chunk",
    cache_policy=_INPUTS_AND_SOURCE_NO_HEADERS,
    cache_expiration=timedelta(days=1),
    retries=1,
)


async def _split_documents(
    docs: list[Any],
    chunking: ChunkingConfig,
    opik_trace_headers: dict[str, str] | None = None,
) -> list[ChunkedDocument]:
    if not docs:
        return []

    semaphore = asyncio.Semaphore(_live_app_config().extraction.doc_concurrency)

    async def _one(doc: Any) -> ChunkedDocument:
        async with semaphore:
            return await clean_and_chunk_task(
                doc, chunking=chunking, opik_trace_headers=opik_trace_headers
            )

    return list(await asyncio.gather(*[_one(doc) for doc in docs]))


def child_embedding_texts(chunked_docs: list[ChunkedDocument]) -> list[str]:
    """Return the unique **Contextual header** texts of all children.

    The texts are sorted so that the cache key of ``embed_children_task`` does
    not depend on the document order.
    """

    return sorted(
        {
            child_embedding_text(
                title=chunked.title,
                heading_path=parent.heading_path,
                content=child.content,
            )
            for chunked in chunked_docs
            for parent in chunked.parents
            for child in parent.children
        }
    )


async def _embed_children(
    texts: list[str],
    *,
    embedding_identity: str,
    opik_trace_headers: dict[str, str] | None = None,
) -> dict[str, list[float]]:
    """Embed the **Child chunk** texts of the run.

    ``embedding_identity`` only feeds the cache key, so that a model change does
    not replay vectors from the previous embedding space.
    """

    log = _get_run_logger()
    with span(
        "_embed_children",
        tags=_EXTRACTION_TAGS,
        trace_headers=opik_trace_headers,
    ):
        if not texts:
            return {}

        vectors = await embed_in_batches(
            texts, get_search_embedding_model(), input_type="document"
        )
        log.info(
            "embed_children: identity=%s n_texts=%d dim=%d",
            embedding_identity,
            len(texts),
            len(vectors[0]) if vectors else 0,
        )
        return dict(zip(texts, vectors, strict=True))


embed_children_task = task(
    _embed_children,
    name="embed-children",
    cache_policy=_INPUTS_NO_HEADERS,
    cache_expiration=timedelta(days=1),
    retries=2,
)


async def _load_rag_rows(
    chunked_docs: list[ChunkedDocument],
    embeddings: dict[str, list[float]],
    database: Any,
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> int:
    """Upsert the document, parent and child rows.

    The task is not cached, because a cache hit would skip the write. The row ids
    are deterministic, so a rerun overwrites the same rows.
    """

    log = _get_run_logger()
    with span(
        "_load_rag_rows",
        tags=_EXTRACTION_TAGS,
        trace_headers=opik_trace_headers,
    ):
        documents_ops = []
        for chunked in chunked_docs:
            documents_ops.append(
                build_rag_row_ops(
                    user_id=user_id,
                    document_id=chunked.document_id,
                    source_uri=chunked.source_uri,
                    source_type=chunked.source_type,
                    title=chunked.title,
                    date=chunked.date,
                    parents=chunked.parents,
                    child_vectors=embeddings,
                )
            )

        rows = await load_rag_rows(database=database, documents_ops=documents_ops)
        log.info(
            "load_rag_rows: documents=%d rows_written=%d",
            len(chunked_docs),
            rows,
        )
        return rows


load_rag_rows_task = task(
    _load_rag_rows,
    name="load-rag-rows",
    cache_policy=NO_CACHE,
    retries=3,
    retry_delay_seconds=10,
)


async def _llm_extract_entities(
    chunked: ChunkedDocument,
    user_id: str,
    llm: BaseLLM | None = None,
    *,
    llm_identity: str,
    prompt_identity: str,
    opik_trace_headers: dict[str, str] | None = None,
) -> RawExtraction:
    """Call the LLM once per **Parent chunk** and merge the extractions.

    ``user_id`` is a ``str`` because an ``ObjectId`` has no JSON form. Prefect
    would hash a pickle instead, which differs per process, and a rerun would
    repeat the LLM calls. ``llm_identity`` and ``prompt_identity`` only feed the
    cache key, so that a model or prompt change does not replay the output of
    the previous one.
    """

    log = _get_run_logger()
    with span(
        "_llm_extract_entities",
        tags=_EXTRACTION_TAGS,
        trace_headers=opik_trace_headers,
    ):
        if not chunked.parents:
            return RawExtraction(
                document_id=chunked.document_id,
                source_uri=chunked.source_uri,
                chunked=chunked,
                extracted=ExtractionResult(),
            )

        if llm is None:
            llm = get_llm()
        semaphore = asyncio.Semaphore(_live_app_config().extraction.llm_concurrency)

        async def _one(parent: ParentChunk) -> ExtractionResult:
            async with semaphore:
                return await extract_entities(
                    llm,
                    parent.content,
                    chunk_id=parent_row_id(
                        PydanticObjectId(user_id), chunked.source_uri, parent.index
                    ),
                )

        per_parent = await asyncio.gather(*[_one(parent) for parent in chunked.parents])

        merged = ExtractionResult()
        for piece in per_parent:
            merged = merged.merge(piece)

        log.info(
            "llm_extract_entities: llm=%s doc_id=%s n_parents=%d n_entities_raw=%d "
            "n_edges_raw=%d",
            llm_identity,
            chunked.document_id,
            len(chunked.parents),
            len(merged.nodes),
            len(merged.edges),
        )
        return RawExtraction(
            document_id=chunked.document_id,
            source_uri=chunked.source_uri,
            chunked=chunked,
            extracted=merged,
        )


llm_extract_entities_task = task(
    _llm_extract_entities,
    name="llm-extract-entities",
    cache_policy=_INPUTS_NO_HEADERS,
    cache_expiration=timedelta(days=1),
    retries=2,
    retry_delay_seconds=15,
)


def _make_extractor_info() -> ExtractorInfo:
    cfg = _live_app_config()
    llm_name = cfg.models.llm.model
    try:
        from importlib.metadata import PackageNotFoundError, version as _pkg_version

        try:
            pkg_version = _pkg_version("tree-memory")
        except PackageNotFoundError:
            pkg_version = "0.0.0+local"
    except Exception:  # noqa: BLE001
        pkg_version = "0.0.0+local"

    return ExtractorInfo(name=llm_name, version=f"tree-memory-{pkg_version}")


def _build_envelope_rejection_row(
    *,
    user_id: PydanticObjectId,
    document_id: PydanticObjectId | None,
    chunk_id: str | None,
    raw_row: dict[str, Any],
    reason: str,
    extractor: ExtractorInfo,
) -> dict[str, Any]:
    rejection = ExtractionRejection(
        user_id=user_id,
        document_id=document_id,
        chunk_id=chunk_id,
        timestamp=datetime.now(tz=UTC),
        rejected_at_stage="envelope",
        rejection_reason=reason,
        raw_row=truncate_raw_row(raw_row),
        extractor=extractor,
    )
    return rejection.model_dump(by_alias=True, exclude={"id"})


def _build_dropped_field_row(
    *,
    user_id: PydanticObjectId,
    document_id: PydanticObjectId | None,
    chunk_id: str | None,
    row_type: str,
    row_subtype: str | None,
    semantic_type: str | None,
    dropped_field: str,
    raw_value: Any,
    reason: str,
    extractor: ExtractorInfo,
) -> dict[str, Any]:
    dropped = ExtractionDroppedField(
        user_id=user_id,
        document_id=document_id,
        chunk_id=chunk_id,
        timestamp=datetime.now(tz=UTC),
        row_type=row_type,
        row_subtype=row_subtype,
        semantic_type=semantic_type,
        dropped_field=dropped_field,
        raw_value=truncate_raw_value(raw_value),
        reason=reason,
        extractor=extractor,
    )
    return dropped.model_dump(by_alias=True, exclude={"id"})


@tracked_span("_validate_raws", tags=_EXTRACTION_TAGS)
async def _validate_raws(
    *,
    raws: list[RawExtraction],
    database: Any,
    user_id: PydanticObjectId,
    extractor: ExtractorInfo,
    opik_trace_headers: dict[str, str] | None = None,
) -> list[RawExtraction]:
    """Drop the invalid parts of the LLM output from ``raws`` in place.

    A row with an invalid envelope is dropped whole. An invalid property is
    dropped alone, and its row stays. Each drop becomes an audit row, including
    the rows that the parser rejected before this step.
    """

    log = _get_run_logger()
    rejection_rows: list[dict[str, Any]] = []
    dropped_field_rows: list[dict[str, Any]] = []
    for raw in raws:
        document_id: PydanticObjectId | None
        try:
            document_id = PydanticObjectId(raw.document_id)
        except Exception:  # noqa: BLE001
            document_id = None

        for rejection in raw.extracted.raw_rejections:
            rejection_rows.append(
                _build_envelope_rejection_row(
                    user_id=user_id,
                    document_id=document_id,
                    chunk_id=rejection.chunk_id or None,
                    raw_row=rejection.raw,
                    reason=rejection.reason,
                    extractor=extractor,
                )
            )
        raw.extracted.raw_rejections = []

        validated_nodes: list[ExtractedNode] = []
        for node in raw.extracted.nodes:
            type_value = (
                node.type.value if hasattr(node.type, "value") else str(node.type)
            )
            envelope = validate_envelope(
                kind="node",
                type=type_value,
                subtype=node.subtype,
                name=node.name,
            )
            if not envelope.ok:
                rejection_rows.append(
                    _build_envelope_rejection_row(
                        user_id=user_id,
                        document_id=document_id,
                        chunk_id=node.chunk_id or None,
                        raw_row={
                            "type": type_value,
                            "subtype": node.subtype,
                            "name": node.name,
                            "properties": node.properties,
                        },
                        reason=envelope.reason or "envelope_invalid",
                        extractor=extractor,
                    )
                )
                log.info(
                    "envelope_rejection node type=%s name=%r reason=%s",
                    type_value,
                    node.name,
                    envelope.reason,
                )
                continue

            parent_schema, extras_schema = get_node_property_schemas(
                type=type_value, subtype=node.subtype
            )
            validated_props, drops = validate_properties(
                node.properties or {}, parent_schema, extras_schema
            )
            for drop in drops:
                dropped_field_rows.append(
                    _build_dropped_field_row(
                        user_id=user_id,
                        document_id=document_id,
                        chunk_id=node.chunk_id or None,
                        row_type=type_value,
                        row_subtype=node.subtype,
                        semantic_type=None,
                        dropped_field=drop.field,
                        raw_value=drop.value,
                        reason=drop.reason,
                        extractor=extractor,
                    )
                )
            node.properties = validated_props
            validated_nodes.append(node)

        validated_edges: list[ExtractedEdge] = []
        for edge in raw.extracted.edges:
            type_value = (
                edge.type.value if hasattr(edge.type, "value") else str(edge.type)
            )
            src_type = (
                edge.source_type.value
                if hasattr(edge.source_type, "value")
                else str(edge.source_type)
            )
            tgt_type = (
                edge.target_type.value
                if hasattr(edge.target_type, "value")
                else str(edge.target_type)
            )
            envelope = validate_envelope(
                kind="edge",
                type=type_value,
                source_type=src_type,
                target_type=tgt_type,
                semantic_type=edge.semantic_type,
            )
            if not envelope.ok:
                rejection_rows.append(
                    _build_envelope_rejection_row(
                        user_id=user_id,
                        document_id=document_id,
                        chunk_id=edge.chunk_id or None,
                        raw_row={
                            "type": type_value,
                            "semantic_type": edge.semantic_type,
                            "source_type": src_type,
                            "source_node_id": edge.source_node_id,
                            "target_type": tgt_type,
                            "target_node_id": edge.target_node_id,
                            "properties": edge.properties,
                        },
                        reason=envelope.reason or "envelope_invalid",
                        extractor=extractor,
                    )
                )
                log.info(
                    "envelope_rejection edge type=%s semantic=%s reason=%s",
                    type_value,
                    edge.semantic_type,
                    envelope.reason,
                )
                continue

            edge_schema = get_edge_property_schema(
                type=type_value, semantic_type=edge.semantic_type
            )
            validated_props, drops = validate_properties(
                edge.properties or {}, edge_schema, None
            )
            for drop in drops:
                dropped_field_rows.append(
                    _build_dropped_field_row(
                        user_id=user_id,
                        document_id=document_id,
                        chunk_id=edge.chunk_id or None,
                        row_type=type_value,
                        row_subtype=None,
                        semantic_type=edge.semantic_type,
                        dropped_field=drop.field,
                        raw_value=drop.value,
                        reason=drop.reason,
                        extractor=extractor,
                    )
                )
            edge.properties = validated_props
            validated_edges.append(edge)

        raw.extracted.nodes = validated_nodes
        raw.extracted.edges = validated_edges

    if rejection_rows:
        await database["extraction_rejections"].insert_many(rejection_rows)
    if dropped_field_rows:
        await database["extraction_dropped_fields"].insert_many(dropped_field_rows)

    return raws


validate_raws_task = task(
    _validate_raws,
    name="validate-raws",
    cache_policy=NO_CACHE,
    retries=1,
)


@tracked_span("_resolve_entities", tags=_EXTRACTION_TAGS)
async def _resolve_entities(
    raws: list[RawExtraction],
    database: Any,
    resolver: CompositeResolver,
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> ResolutionOutput:
    """Resolve the extracted entity names against the user's stored nodes.

    The resolver runs once per type, so an alias cannot match a node of another
    type. The candidates include ``name`` and ``canonical_name``, because a new
    mention can match either one.
    """

    log = _get_run_logger()
    resolution_cfg = _live_app_config().extraction.resolution
    cap = resolution_cfg.max_candidates_per_type

    entities: list[tuple[str, NodeType]] = []
    entities_by_doc: dict[str, list[tuple[NodeType, str]]] = {}
    node_by_key: dict[str, ExtractedNode] = {}
    for raw in raws:
        per_doc: list[tuple[NodeType, str]] = []
        for node in raw.extracted.nodes:
            if node.type not in LLM_EXTRACTABLE_NODE_TYPES:
                continue
            entities.append((node.name, node.type))
            per_doc.append((node.type, node.name))
            node_by_key[make_entity_key(raw.document_id, node.type, node.name)] = node
        entities_by_doc[raw.document_id] = per_doc

    if not entities:
        log.info(
            "resolve_entities: n_entities=0 n_per_type={} candidates_seen_by_type={}"
        )
        return ResolutionOutput()

    by_type: dict[NodeType, list[tuple[str, NodeType]]] = {}
    for name, etype in entities:
        by_type.setdefault(etype, []).append((name, etype))

    candidates_seen_by_type: dict[str, int] = {}
    name_to_owner_id: dict[str, str] = {}
    resolved_by_key: dict[str, ResolvedEntity] = {}
    embeddable_text_by_key: dict[str, str] = {}

    for etype, entity_pairs in by_type.items():
        collection = database[MEMORY_COLLECTION]
        cursor = collection.find(
            {
                "user_id": user_id,
                "kind": "node",
                "type": etype.value,
                "merged_into": {"$in": [None, "", False]},
            },
            projection={
                "_id": 1,
                "name": 1,
                "canonical_name": 1,
                "aliases": 1,
            },
        ).limit(cap)

        candidate_docs: list[dict[str, Any]] = []
        async for doc in cursor:
            candidate_docs.append(doc)

        seen = len(candidate_docs)
        candidates_seen_by_type[etype.value] = seen
        if seen >= cap:
            log.warning(
                "%s candidate fetch hit cap (%d); resolution accuracy may degrade",
                etype.value.upper(),
                cap,
            )

        candidate_names: set[str] = set()
        alias_map: dict[str, list[str]] = {}
        for doc in candidate_docs:
            owner_id = str(doc.get("_id"))
            doc_name = doc.get("name")
            doc_canonical = doc.get("canonical_name")
            aliases = doc.get("aliases") or []

            if doc_name:
                candidate_names.add(doc_name)
                name_to_owner_id.setdefault(
                    make_type_name_key(etype, doc_name), owner_id
                )
            if doc_canonical:
                candidate_names.add(doc_canonical)
                name_to_owner_id.setdefault(
                    make_type_name_key(etype, doc_canonical), owner_id
                )
                alias_map.setdefault(doc_canonical, []).extend(aliases)
            elif doc_name:
                alias_map.setdefault(doc_name, []).extend(aliases)

        existing_entities = {etype: sorted(candidate_names)}
        results = await resolver.resolve_with_types(
            entity_pairs,
            existing_entities=existing_entities,
            existing_aliases=alias_map,
        )
        for (name, _t), resolved in zip(entity_pairs, results):
            for doc_id, doc_entities in entities_by_doc.items():
                if (etype, name) in doc_entities:
                    key = make_entity_key(doc_id, etype, name)
                    resolved_by_key[key] = resolved
                    node = node_by_key.get(key)
                    embeddable_text_by_key[key] = prospective_entity_embedding_text(
                        entity_type=etype,
                        name=name,
                        canonical_name=resolved.canonical_name,
                        properties=(node.properties or {}) if node is not None else {},
                    )
                    break

    n_per_type = {t.value: len(v) for t, v in by_type.items()}
    log.info(
        "resolve_entities: n_entities=%d n_per_type=%s candidates_seen_by_type=%s",
        len(entities),
        n_per_type,
        candidates_seen_by_type,
    )

    return ResolutionOutput(
        entities=entities,
        resolved_by_key=resolved_by_key,
        name_to_owner_id=name_to_owner_id,
        candidates_seen_by_type=candidates_seen_by_type,
        embeddable_text_by_key=embeddable_text_by_key,
    )


resolve_entities_task = task(
    _resolve_entities,
    name="resolve-entities",
    cache_policy=NO_CACHE,
    retries=1,
)


async def _embed_entities(
    texts: list[str],
    *,
    embedding_identity: str,
    opik_trace_headers: dict[str, str] | None = None,
) -> dict[str, list[float]]:
    """Embed the entity texts of the run.

    ``embedding_identity`` only feeds the cache key, as in ``_embed_children``.
    """

    log = _get_run_logger()
    with span(
        "_embed_entities",
        tags=_EXTRACTION_TAGS,
        trace_headers=opik_trace_headers,
    ):
        if not texts:
            return {}

        embedding_model = get_search_embedding_model()
        vectors = await embed_in_batches(texts, embedding_model, input_type="document")
        log.info(
            "embed_entities: identity=%s n_texts=%d dim=%d",
            embedding_identity,
            len(texts),
            len(vectors[0]) if vectors else 0,
        )
        return dict(zip(texts, vectors, strict=True))


embed_entities_task = task(
    _embed_entities,
    name="embed-entities",
    cache_policy=_INPUTS_NO_HEADERS,
    cache_expiration=timedelta(days=1),
    retries=2,
)


@tracked_span("_dedupe_entities", tags=_EXTRACTION_TAGS)
async def _dedupe_entities(
    resolved: ResolutionOutput,
    embeddings: EmbeddingMap,
    database: Any,
    dedup_config: DeduplicationConfig,
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> DedupMap:
    """Look for a stored duplicate of each resolved entity.

    ``dedupe_entity`` only reads, so the calls can run concurrently.
    """

    log = _get_run_logger()

    semaphore = asyncio.Semaphore(_live_app_config().extraction.dedup_concurrency)

    async def _one(key: str, resolved_entity: ResolvedEntity) -> DedupDecision:
        doc_id, type_value, name = key.split("|", maxsplit=2)
        entity_type = NodeType(type_value)

        embeddable_text = resolved.embeddable_text_by_key.get(
            key, resolved_entity.canonical_name
        )
        embedding = embeddings.vectors.get(embeddable_text) or []

        if not embedding or not dedup_config.enabled:
            return DedupDecision(action="none")

        prospective_id = build_node_id(user_id, entity_type, _normalize(name))
        async with semaphore:
            raw = await dedupe_entity(
                database=database,
                user_id=user_id,
                name=name,
                entity_type=entity_type,
                embedding=embedding,
                config=dedup_config,
                incoming_node_id=prospective_id,
            )
        return _to_decision(raw, prospective_id)

    items = list(resolved.resolved_by_key.items())
    results = await asyncio.gather(
        *[_one(key, resolved_entity) for key, resolved_entity in items]
    )

    decisions: dict[str, DedupDecision] = {}
    n_merged = n_flagged = n_none = 0
    for (key, _resolved_entity), decision in zip(items, results):
        decisions[key] = decision
        if decision.action == "merged":
            n_merged += 1
        elif decision.action == "flagged":
            n_flagged += 1
        else:
            n_none += 1

    log.info(
        "dedupe_entities: n_merged=%d n_flagged=%d n_none=%d",
        n_merged,
        n_flagged,
        n_none,
    )
    return DedupMap(decisions=decisions)


def _to_decision(result: DeduplicationResult, prospective_id: str) -> DedupDecision:
    """Convert the result, and ignore a match of the entity with itself.

    A rerun finds the node that the previous run wrote under the same id.
    """

    if result.action != "none" and result.matched_node_id == prospective_id:
        return DedupDecision(action="none")
    return DedupDecision(
        action=result.action,
        matched_node_id=result.matched_node_id,
        matched_node_name=result.matched_node_name,
        similarity_score=result.similarity_score,
        match_type=result.match_type,
    )


dedupe_entities_task = task(
    _dedupe_entities,
    name="dedupe-entities",
    cache_policy=NO_CACHE,
    retries=1,
)


@tracked_span("_apply_writes", tags=_EXTRACTION_TAGS)
async def _apply_writes(
    raws: list[RawExtraction],
    resolved: ResolutionOutput,
    embeddings: EmbeddingMap,
    dedup_results: DedupMap,
    database: Any,
    resolver: CompositeResolver,
    dedup_config: DeduplicationConfig,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId,
    extractor: ExtractorInfo | None = None,
    opik_trace_headers: dict[str, str] | None = None,
) -> WriteSummary:
    """Write the entities and edges of the run.

    ``load_rag_rows_task`` already wrote the document and chunk rows, so only
    their edges are added here. Extracted edges refer to nodes by name. They are
    mapped to node ids, and edges that become identical collapse into one.
    Only ``related_to`` edges carry ``extractor``, because the LLM extracts no
    other edge type. All writes are upserts, so a rerun is safe.
    """

    log = _get_run_logger()

    summary = WriteSummary(documents_processed=len(raws))
    name_to_target_id: dict[str, str] = {}

    structural_edges: list[ExtractedEdge] = []
    for raw in raws:
        structural_edges.extend(
            build_structural_entries(
                source_uri=raw.chunked.source_uri,
                parents=raw.chunked.parents,
                reference_uris=raw.chunked.reference_uris,
            ).edges
        )
        name_to_target_id.update(_rag_row_id_map(user_id, raw.chunked))

    for raw in raws:
        for node in raw.extracted.nodes:
            if node.type not in LLM_EXTRACTABLE_NODE_TYPES:
                continue

            key = make_entity_key(raw.document_id, node.type, node.name)
            resolved_entity = resolved.resolved_by_key.get(key)
            decision = dedup_results.decisions.get(key, DedupDecision(action="none"))

            target_id = await _dispatch_entity_write(
                database=database,
                embedding_model=embedding_model,
                resolver=resolver,
                user_id=user_id,
                node=node,
                source_document_id=raw.document_id,
                resolved_entity=resolved_entity,
                decision=decision,
                embeddings=embeddings,
                resolved=resolved,
                dedup_config=dedup_config,
                summary=summary,
                extractor=extractor,
            )
            name_to_target_id[make_type_name_key(node.type, node.name)] = target_id

    mentions: list[ExtractedEdge] = []
    for raw in raws:
        person_names = {
            n.name for n in raw.extracted.nodes if n.type == NodeType.PERSON
        }
        for person in person_names:
            mentions.append(
                ExtractedEdge(
                    source_node_id=raw.chunked.source_uri,
                    source_type=NodeType.DOCUMENT,
                    target_node_id=person,
                    target_type=NodeType.PERSON,
                    type=EdgeType.MENTIONS,
                )
            )

    all_edges: list[ExtractedEdge] = []
    all_edges.extend(structural_edges)
    all_edges.extend(mentions)
    for raw in raws:
        all_edges.extend(raw.extracted.edges)

    seen_edge_ids: dict[str, ExtractedEdge] = {}
    for edge in all_edges:
        src_id = _remap_endpoint(
            edge.source_type, edge.source_node_id, name_to_target_id, user_id
        )
        tgt_id = _remap_endpoint(
            edge.target_type, edge.target_node_id, name_to_target_id, user_id
        )

        if not _edge_endpoints_valid(edge, src_id, tgt_id):
            continue

        edge_id = build_edge_id(src_id, edge.type, tgt_id)
        seen_edge_ids[edge_id] = ExtractedEdge(
            source_node_id=src_id,
            source_type=edge.source_type,
            target_node_id=tgt_id,
            target_type=edge.target_type,
            type=edge.type,
            semantic_type=edge.semantic_type,
            properties=edge.properties,
            chunk_id=edge.chunk_id,
        )

    edge_ops: list[UpdateOne] = []
    source_document_ids = [PydanticObjectId(raw.document_id) for raw in raws]
    for edge_id, edge in seen_edge_ids.items():
        edge_type_value = (
            edge.type.value if hasattr(edge.type, "value") else str(edge.type)
        )
        edge_extractor = extractor if edge_type_value == "related_to" else None
        edge_ops.append(
            _build_edge_op(
                user_id=user_id,
                edge=edge,
                edge_id=edge_id,
                source_document_ids=source_document_ids,
                extractor=edge_extractor,
            )
        )
        summary.edges_written += 1

    if edge_ops:
        await database[MEMORY_COLLECTION].bulk_write(edge_ops, ordered=False)

    log.info(
        "apply_writes: nodes_written=%d edges_written=%d same_as_emitted=%d "
        "nodes_merged=%d nodes_flagged=%d",
        summary.nodes_written,
        summary.edges_written,
        summary.same_as_edges_emitted,
        summary.nodes_merged,
        summary.nodes_flagged,
    )
    return summary


def _rag_row_id_map(
    user_id: PydanticObjectId, chunked: ChunkedDocument
) -> dict[str, str]:
    """Map the RAG row names of one document to the ids that the loader wrote.

    Without this map, ``_remap_endpoint`` would normalize the names and point the
    structural edges at ids that do not exist.
    """

    ids = {
        make_type_name_key(NodeType.DOCUMENT, chunked.source_uri): document_row_id(
            user_id, chunked.source_uri
        )
    }
    for parent in chunked.parents:
        ids[
            make_type_name_key(
                NodeType.CHUNK, parent_chunk_name(chunked.source_uri, parent.index)
            )
        ] = parent_row_id(user_id, chunked.source_uri, parent.index)
        for child in parent.children:
            ids[
                make_type_name_key(
                    NodeType.CHUNK,
                    child_chunk_name(chunked.source_uri, parent.index, child.index),
                )
            ] = child_row_id(user_id, chunked.source_uri, parent.index, child.index)
    return ids


def _remap_endpoint(
    etype: NodeType,
    name: str,
    name_to_target_id: dict[str, str],
    user_id: PydanticObjectId,
) -> str:
    """Map an endpoint name to a node id.

    An endpoint that this run did not write gets the id built from its
    normalized name.
    """

    mapped = name_to_target_id.get(make_type_name_key(etype, name))
    if mapped is not None:
        return mapped
    return build_node_id(user_id, etype, _normalize(name))


def _edge_endpoints_valid(edge: ExtractedEdge, src_id: str, tgt_id: str) -> bool:
    """Reject the self-loops that appear when both endpoints merge into one node."""

    return src_id != tgt_id


async def _dispatch_entity_write(
    *,
    database: Any,
    embedding_model: BaseEmbeddingModel,
    resolver: CompositeResolver,
    user_id: PydanticObjectId,
    node: ExtractedNode,
    source_document_id: str,
    resolved_entity: ResolvedEntity | None,
    decision: DedupDecision,
    embeddings: EmbeddingMap,
    resolved: ResolutionOutput,
    dedup_config: DeduplicationConfig,
    summary: WriteSummary,
    extractor: ExtractorInfo | None = None,
) -> str:
    """Write one extracted entity and update the counters in ``summary``.

    ``add_entity`` embeds the entity text itself. ``_CachedSingleEmbedding`` hands
    it the vector from ``embed_entities_task``, which saves a second embedding
    call. ``add_entity`` also repeats the dedup search. Its result decides the
    write, because the index can change after ``dedupe_entities_task``.
    """

    key = make_entity_key(source_document_id, node.type, node.name)
    canonical = (
        resolved_entity.canonical_name if resolved_entity is not None else node.name
    )
    embeddable_text = resolved.embeddable_text_by_key.get(key)
    cached_vec = (
        embeddings.vectors.get(embeddable_text)
        if embeddable_text is not None
        else embeddings.vectors.get(canonical)
    )
    model_for_call: BaseEmbeddingModel = (
        _CachedSingleEmbedding(cached_vec) if cached_vec else embedding_model
    )

    candidate_names = sorted(
        {
            name
            for ttype, name in (key.split("|")[1:] for key in resolved.resolved_by_key)
            if NodeType(ttype) == node.type
        }
    )

    target_id, _resolved, dedup_result = await add_entity(
        database=database,
        embedding_model=model_for_call,
        resolver=resolver,
        user_id=user_id,
        name=node.name,
        entity_type=node.type,
        subtype=node.subtype,
        properties=node.properties,
        source_id=PydanticObjectId(source_document_id),
        dedup_config=dedup_config,
        candidate_names=candidate_names,
        extractor=extractor,
    )

    summary.nodes_written += 1
    if dedup_result.action == "merged":
        summary.nodes_merged += 1
    elif dedup_result.action == "flagged":
        summary.nodes_flagged += 1
        summary.same_as_edges_emitted += 1

    if decision.action == "merged" and dedup_result.action != "merged":
        pass

    return target_id


class _CachedSingleEmbedding(BaseEmbeddingModel):
    """Return one precomputed vector for any text.

    The vector that dedup searches with is also the vector that is stored, so it
    has the ``document`` **Embedding role**. ``embed`` ignores ``input_type``.
    """

    def __init__(self, vector: list[float]) -> None:
        self._vector = vector

    @property
    def dimensions(self) -> int:
        return len(self._vector)

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        return [self._vector for _ in texts]


def _build_edge_op(
    *,
    user_id: PydanticObjectId,
    edge: ExtractedEdge,
    edge_id: str,
    source_document_ids: list[PydanticObjectId],
    extractor: ExtractorInfo | None = None,
) -> UpdateOne:
    now = datetime.now(tz=UTC)
    set_stage: dict[str, Any] = {
        "user_id": user_id,
        "kind": "edge",
        "type": edge.type.value,
        "semantic_type": edge.semantic_type,
        "source_node_id": edge.source_node_id,
        "source_type": edge.source_type.value,
        "target_node_id": edge.target_node_id,
        "target_type": edge.target_type.value,
        "properties": {
            "$mergeObjects": [
                {"$ifNull": ["$properties", {}]},
                edge.properties,
            ]
        },
        "sources": {
            "$setUnion": [
                {"$ifNull": ["$sources", []]},
                source_document_ids,
            ]
        },
        "created_at": {"$ifNull": ["$created_at", now]},
        "updated_at": now,
    }
    if extractor is not None:
        set_stage["extractor"] = extractor.model_dump()
    return UpdateOne(
        {"_id": edge_id},
        [{"$set": set_stage}],
        upsert=True,
    )


apply_writes_task = task(
    _apply_writes,
    name="apply-writes",
    cache_policy=NO_CACHE,
    retries=3,
    retry_delay_seconds=10,
)


async def _coordinate_sharded_extraction(
    *,
    user_id: PydanticObjectId,
    document_ids: list[str] | None,
    opik_trace_headers: dict[str, str] | None = None,
) -> FanOutStats:
    log = _get_run_logger()
    num_shards = _live_app_config().extraction.num_shards

    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = client[settings.mongo.mongo_initdb_database]

    if document_ids is None:
        ids = await _resolve_pending_document_ids(database=database, user_id=user_id)
        log.info(
            "extraction fan-out: resolved %d pending document(s) for user_id=%s",
            len(ids),
            user_id,
        )
    else:
        ids = list(document_ids)
        log.info(
            "extraction fan-out: using %d explicit document_id(s) for user_id=%s",
            len(ids),
            user_id,
        )

    if not ids:
        log.info(
            "extraction fan-out: no pending documents for user_id=%s — nothing "
            "to do (no child runs)",
            user_id,
        )
        return FanOutStats(shards_total=0)

    shards = _partition_into_shards(ids, num_shards)
    log.info(
        "extraction fan-out: partitioned %d document(s) into %d shard(s) "
        "(num_shards=%d)",
        len(ids),
        len(shards),
        num_shards,
    )

    return await _fan_out_extraction(
        user_id=user_id,
        shards=shards,
        run_deployment=run_deployment,
        opik_trace_headers=opik_trace_headers,
    )


@flow(name="memory-extract-etl-coordinator", log_prints=True)
async def memory_extract_etl_coordinator(
    user_id: PydanticObjectId,
    document_ids: list[str] | None = None,
) -> FanOutStats:
    """Split a user's documents into shards and run one extraction worker per shard.

    ``document_ids=None`` selects the documents that are not ingested yet. A
    failed shard does not stop the others. It is recorded in
    ``FanOutStats.failures``. Indexing is a separate phase of
    ``offline_pipeline``.
    """

    configure_opik()
    try:
        with span(
            "memory-extract-etl-coordinator",
            tags=_EXTRACTION_TAGS,
            metadata=_EXTRACTION_METADATA,
        ):
            headers = get_distributed_trace_headers()
            return await _coordinate_sharded_extraction(
                user_id=user_id,
                document_ids=document_ids,
                opik_trace_headers=headers,
            )
    finally:
        flush_opik()


@flow(name="memory-extract-etl-worker", log_prints=True)
async def memory_extract_etl_worker(
    user_id: PydanticObjectId,
    document_ids: list[str] | None = None,
    opik_trace_headers: dict[str, str] | None = None,
) -> WriteSummary:
    """Extract the memory of one user's documents, without indexing it.

    A missing or empty ``document_ids`` selects every document with ``content``,
    including the ones that are already ingested. ``opik_trace_headers`` joins the
    run to the caller's trace.

    Prefect runs each flow in its own process, so Opik is configured here. It must
    be configured before the first model is built, or the LLM calls are not traced.
    """

    log = _get_run_logger()
    configure_opik()

    try:
        with span(
            "memory-extract-etl-worker",
            tags=_EXTRACTION_TAGS,
            trace_headers=opik_trace_headers,
            metadata=_EXTRACTION_METADATA,
        ):
            return await _run_extraction_worker_body(
                user_id=user_id,
                document_ids=document_ids,
                log=log,
            )
    finally:
        flush_opik()


async def _assert_vector_index_dimensions(
    client: AsyncMongoClient, log: logging.Logger
) -> None:
    """Fail when the live vector index disagrees with the settings.

    A missing index is not an error, because the indexing phase creates it.
    """

    try:
        await assert_settings_match_live_vector_index(
            client, settings.mongo.mongo_initdb_database
        )
    except RuntimeError as exc:
        if "vector_index not found" not in str(exc):
            raise
        log.info("vector_index not provisioned yet; the indexing phase creates it.")


async def _run_extraction_worker_body(
    *,
    user_id: PydanticObjectId,
    document_ids: list[str] | None,
    log: logging.Logger,
) -> WriteSummary:
    """Run the extraction stages in order.

    The config and the dedup thresholds are checked before any row is written.
    The **Pre-warm** runs after the check for documents, so an empty run never
    wakes a GPU. It runs before the first stage, so a dead server fails the run
    before any document is processed.

    The order of the graph stages matters:

    - ``ensure_self_person`` runs first, because a user created in ``rag`` mode has
      no ``person:self`` node.
    - Validation runs before the first-person resolver, because malformed
      properties would break the later stages.
    - Preference names are canonicalized before supersession, because the row ids
      derive from the names.
    - Supersession runs before dedup, so that a contradiction is not merged as a
      duplicate.

    Supersession, dedup and the writes use the search embedding model, because
    they compare or store persisted vectors. The resolver uses its own model,
    and its vectors are never stored.
    """

    headers = get_distributed_trace_headers()

    try:
        config = load_app_config()
    except Exception as exc:
        unwrapped = _unwrap_validation_error(exc)
        raise unwrapped from exc
    mode = config.memory.mode
    dedup_config = _build_dedup_config()

    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = client[settings.mongo.mongo_initdb_database]
    await _assert_vector_index_dimensions(client, log)

    if document_ids:
        docs = await Document.find(
            {
                "_id": {"$in": [PydanticObjectId(did) for did in document_ids]},
                "user_id": user_id,
            }
        ).to_list()
    else:
        docs = await Document.find(
            {"user_id": user_id, "content": {"$ne": None}}
        ).to_list()

    log.info(
        "Processing %d documents in %s mode (user_id=%s)", len(docs), mode, user_id
    )

    if not docs:
        return WriteSummary(documents_processed=0)

    if mode == "rag":
        await prewarm_models(*modal_backed_models("search_embedding"))
    else:
        await prewarm_models(
            *modal_backed_models("llm", "resolution_embedding", "search_embedding")
        )

    chunked_docs: list[ChunkedDocument] = await _split_documents(
        docs, config.memory.chunking, opik_trace_headers=headers
    )

    embedding_identity = search_embedding_identity()
    extraction_llm_identity = llm_identity()
    child_vectors = await embed_children_task(
        child_embedding_texts(chunked_docs),
        embedding_identity=embedding_identity,
        opik_trace_headers=headers,
    )

    rag_rows = await load_rag_rows_task(
        chunked_docs,
        child_vectors,
        database,
        user_id,
        opik_trace_headers=headers,
    )

    if mode == "rag":
        summary = WriteSummary(
            documents_processed=len(docs),
            nodes_written=rag_rows,
            edges_written=0,
        )
        log.info(
            "memory_extract_etl_worker complete (rag): documents=%d nodes_written=%d",
            summary.documents_processed,
            summary.nodes_written,
        )
        return summary

    resolution_embedding_model = get_resolution_embedding_model()
    search_embedding_model = get_search_embedding_model()
    resolver = _build_resolver(resolution_embedding_model)

    user = await User.get(user_id)
    if user is None:
        raise ValueError(f"User {user_id} not found; cannot run extraction.")
    await user.ensure_self_person()

    prompt_identity = extraction_prompt_identity()
    raws: list[RawExtraction] = []
    for chunked in chunked_docs:
        raws.append(
            await llm_extract_entities_task(
                chunked,
                str(user_id),
                llm_identity=extraction_llm_identity,
                prompt_identity=prompt_identity,
                opik_trace_headers=headers,
            )
        )

    extractor = _make_extractor_info()
    await validate_raws_task(
        raws=raws,
        database=database,
        user_id=user_id,
        extractor=extractor,
        opik_trace_headers=headers,
    )

    for raw in raws:
        raw.extracted.nodes = redirect_first_person(raw.extracted.nodes, user)

    canonicalize_preference_names(raws)

    judge_llm = get_llm()
    await resolve_supersessions(
        database=database,
        user_id=user_id,
        llm=judge_llm,
        embedding_model=search_embedding_model,
        raws=raws,
    )

    await write_self_has_preference_edges(database=database, user_id=user_id, raws=raws)

    resolved = await resolve_entities_task(
        raws, database, resolver, user_id, opik_trace_headers=headers
    )

    embeddable_texts = sorted(set(resolved.embeddable_text_by_key.values()))
    vectors = await embed_entities_task(
        embeddable_texts,
        embedding_identity=embedding_identity,
        opik_trace_headers=headers,
    )
    embeddings = EmbeddingMap(vectors=vectors)

    dedup_results = await dedupe_entities_task(
        resolved,
        embeddings,
        database,
        dedup_config,
        user_id,
        opik_trace_headers=headers,
    )

    summary = await apply_writes_task(
        raws,
        resolved,
        embeddings,
        dedup_results,
        database,
        resolver,
        dedup_config,
        search_embedding_model,
        user_id,
        extractor,
        opik_trace_headers=headers,
    )
    summary.nodes_written += rag_rows

    log.info(
        "memory_extract_etl_worker complete (graphrag): documents=%d "
        "nodes_written=%d edges_written=%d "
        "nodes_merged=%d nodes_flagged=%d same_as_edges_emitted=%d",
        summary.documents_processed,
        summary.nodes_written,
        summary.edges_written,
        summary.nodes_merged,
        summary.nodes_flagged,
        summary.same_as_edges_emitted,
    )
    return summary


_INDEXING_TAGS = TAGS_INDEXING
_INDEXING_METADATA = pipeline_metadata("indexing")


async def _embed_nodes(
    client: Any,
    database: str,
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> int:
    """Embed the user's nodes that have no vector yet.

    There is no **Pre-warm** here, because a backfill usually has nothing to embed
    and the warm-up would wake a GPU.
    """

    with span(
        "embed_nodes_task", tags=_INDEXING_TAGS, trace_headers=opik_trace_headers
    ):
        embedding_model = get_embedding_model()
        return await embed_nodes(client, database, embedding_model, user_id)


async def _ensure_indexes(
    client: Any,
    database: str,
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> None:
    with span(
        "ensure_indexes_task", tags=_INDEXING_TAGS, trace_headers=opik_trace_headers
    ):
        embedding_model = get_embedding_model()
        await ensure_indexes(
            client, database, embedding_model=embedding_model, user_id=user_id
        )


embed_nodes_task = task(
    _embed_nodes,
    name="embed-kg-nodes",
    retries=1,
    retry_delay_seconds=10,
    cache_policy=NO_CACHE,
)

ensure_indexes_task = task(
    _ensure_indexes,
    name="ensure-kg-indexes",
    retries=1,
    retry_delay_seconds=5,
    cache_policy=NO_CACHE,
)


@flow(name="memory-indexing-etl", log_prints=True)
async def memory_indexing(
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> int:
    """Embed the user's rows that lack a vector and ensure the search indexes.

    Returns the number of embedded rows. The index is compared with the settings
    last, so that a newly created index passes. A dimension mismatch fails the
    run, because later runs would write vectors that the index cannot search.
    """

    configure_opik()
    try:
        with span(
            "memory-indexing-etl",
            tags=_INDEXING_TAGS,
            trace_headers=opik_trace_headers,
            metadata=_INDEXING_METADATA,
        ):
            client = await init_mongodb(
                settings.mongo.mongo_uri.get_secret_value(),
                settings.mongo.mongo_initdb_database,
            )
            database = settings.mongo.mongo_initdb_database

            headers = get_distributed_trace_headers()

            count = await embed_nodes_task(
                client, database, user_id, opik_trace_headers=headers
            )
            await ensure_indexes_task(
                client, database, user_id, opik_trace_headers=headers
            )

            await assert_settings_match_live_vector_index(client, database)

            logger.info(
                "Indexing pipeline finished for user_id=%s. Embedded %d nodes.",
                user_id,
                count,
            )
            return count
    finally:
        flush_opik()


_CLUSTERING_TAGS = TAGS_CLUSTERING
_CLUSTERING_METADATA = pipeline_metadata("clustering")


class ClusteringStats(BaseModel):
    """What one **Clustering run** did.

    When ``skipped_reason`` is set, nothing was written and the rows of the
    previous run stay in place.
    """

    run_id: str | None = Field(
        default=None,
        description="This run's id (the Prefect flow-run id); stamped on every row.",
    )
    chunks_total: int = Field(
        default=0, description="Embedded child chunks the run loaded."
    )
    clustered: int = Field(
        default=0, description="Chunks HDBSCAN placed in a cluster (non-noise)."
    )
    noise: int = Field(default=0, description="Chunks labelled -1 (placed nowhere).")
    clusters: int = Field(default=0, description="Memory clusters written.")
    skipped_reason: str | None = Field(
        default=None,
        description="Why nothing was written; None on a run that clustered.",
    )
    up_to_date: bool = Field(
        default=False,
        description=(
            "True when the skip is 'the latest run is still current' — the "
            "cache working, so it logs at INFO, not WARNING."
        ),
    )


def _clustering_run_id() -> str:
    """Return the id that marks the rows of this run.

    It is the Prefect flow-run id, so an operator can look the run up in the
    Prefect UI. Outside a flow run it is a new uuid.
    """

    run_id = prefect_flow_run.id
    return str(run_id) if run_id else uuid4().hex


def _stack_embeddings(embeddings: list[list[float]]) -> np.ndarray:
    """Stack the vectors into an ``(n, d)`` matrix.

    Bad vectors are rejected here, because UMAP would fail on them later with an
    unclear error. UMAP computes in single precision, so ``float32`` loses nothing.
    """

    try:
        matrix = np.asarray(embeddings, dtype=np.float32)
    except ValueError as exc:
        widths = sorted({len(vector) for vector in embeddings})
        raise ValueError(
            f"Child embeddings have mixed widths {widths}: every row must carry "
            "the same number of dimensions. Re-embed the corpus after an "
            "embedding-model change (make memory-run-indexing-pipeline)."
        ) from exc

    if matrix.ndim != 2:
        raise ValueError(
            f"Child embeddings must stack into an (n, d) matrix; got shape "
            f"{matrix.shape}. Some rows carry an empty embedding."
        )

    non_finite = int(np.count_nonzero(~np.isfinite(matrix).all(axis=1)))
    if non_finite:
        raise ValueError(
            f"{non_finite} of {len(matrix)} child embeddings contain NaN or inf "
            "values; UMAP refuses them, so the run cannot produce coordinates. "
            "Re-embed those chunks (make memory-run-indexing-pipeline)."
        )
    return matrix


async def _load_child_embeddings(
    client: Any,
    database: str,
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> list[ChildEmbeddingRow]:
    with span(
        "load_child_embeddings_task",
        tags=_CLUSTERING_TAGS,
        trace_headers=opik_trace_headers,
    ):
        return await load_child_embeddings(client, database, user_id)


load_child_embeddings_task = task(
    _load_child_embeddings,
    name="load-child-embeddings",
    retries=3,
    retry_delay_seconds=5,
    cache_policy=NO_CACHE,
)


async def _reduce_and_cluster(
    embeddings: list[list[float]],
    config: ClusteringConfig,
    opik_trace_headers: dict[str, str] | None = None,
) -> ClusteringResult:
    """Run ``reduce_and_cluster`` as a task with one retry.

    The retry covers two processes that compile umap's kernels into the same numba
    cache at once. The fit is deterministic, so more retries would not help.
    """

    with span(
        "reduce_and_cluster_task",
        tags=_CLUSTERING_TAGS,
        trace_headers=opik_trace_headers,
    ):
        return reduce_and_cluster(_stack_embeddings(embeddings), config)


reduce_and_cluster_task = task(
    _reduce_and_cluster,
    name="reduce-and-cluster",
    retries=1,
    retry_delay_seconds=5,
    cache_policy=NO_CACHE,
)


async def _write_clustering_run(
    client: Any,
    database: str,
    user_id: PydanticObjectId,
    *,
    run_id: str,
    chunk_ids: list[str],
    labels: list[int],
    coords: list[tuple[float, float]],
    clusters: list[MemoryClusterInfo],
    now: datetime,
    config_fingerprint: str | None = None,
    opik_trace_headers: dict[str, str] | None = None,
) -> ClusterWriteCounts:
    with span(
        "write_clustering_run_task",
        tags=_CLUSTERING_TAGS,
        trace_headers=opik_trace_headers,
    ):
        return await write_clustering_run(
            client,
            database,
            user_id,
            run_id=run_id,
            chunk_ids=chunk_ids,
            labels=labels,
            coords=coords,
            clusters=clusters,
            now=now,
            config_fingerprint=config_fingerprint,
        )


def _clustering_fingerprint(config: ClusteringConfig) -> str:
    """Hash the settings that decide a run's output, for ``unchanged_run_id``."""

    payload = {
        "umap": config.umap.model_dump(mode="json"),
        "hdbscan": config.hdbscan.model_dump(mode="json"),
    }
    encoded = json.dumps(payload, sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


write_clustering_run_task = task(
    _write_clustering_run,
    name="write-clustering-run",
    retries=3,
    retry_delay_seconds=5,
    cache_policy=NO_CACHE,
)


def _build_cluster_infos(
    *,
    sizes: dict[int, int],
    centroids: dict[int, tuple[float, float]],
) -> list[MemoryClusterInfo]:
    """Name the clusters ``Cluster 1`` to ``Cluster K``, largest first.

    A rerun on a changed corpus may renumber them.
    """

    ranked = sorted(sizes, key=lambda cluster_id: (-sizes[cluster_id], cluster_id))
    return [
        MemoryClusterInfo(
            cluster_id=cluster_id,
            label=f"Cluster {rank}",
            size=sizes[cluster_id],
            centroid_x=centroids[cluster_id][0],
            centroid_y=centroids[cluster_id][1],
        )
        for rank, cluster_id in enumerate(ranked, start=1)
    ]


@flow(name="memory-clustering-etl", log_prints=True)
async def memory_clustering(
    user_id: PydanticObjectId,
    opik_trace_headers: dict[str, str] | None = None,
) -> ClusteringStats:
    """Cluster one user's **Child chunk** embeddings and store the result.

    The run is skipped, and the previous one kept, when the corpus has fewer chunks
    than ``min_cluster_size`` or when nothing changed since the last run. A run that
    finds only noise is still written, so the map can draw its chunks.
    """

    configure_opik()
    log = _get_run_logger()
    try:
        with span(
            "memory-clustering-etl",
            tags=_CLUSTERING_TAGS,
            trace_headers=opik_trace_headers,
            metadata=_CLUSTERING_METADATA,
        ):
            config = _live_app_config().memory.clustering
            run_id = _clustering_run_id()
            client = await init_mongodb(
                settings.mongo.mongo_uri.get_secret_value(),
                settings.mongo.mongo_initdb_database,
            )
            database = settings.mongo.mongo_initdb_database

            headers = get_distributed_trace_headers()

            fingerprint = _clustering_fingerprint(config)
            current = await unchanged_run_id(
                client, database, user_id, config_fingerprint=fingerprint
            )
            if current is not None:
                reason = f"run {current} is still current (same chunks and config)"
                log.info("clustering skipped (cached): %s", reason)
                return ClusteringStats(
                    run_id=run_id, skipped_reason=reason, up_to_date=True
                )

            rows = await load_child_embeddings_task(
                client, database, user_id, opik_trace_headers=headers
            )

            minimum = config.hdbscan.min_cluster_size
            if len(rows) < minimum:
                reason = f"{len(rows)} child embeddings < min_cluster_size {minimum}"
                log.warning(
                    "clustering skipped: %s. Ingest more documents, or lower "
                    "memory.clustering.hdbscan.min_cluster_size "
                    "(TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE).",
                    reason,
                )
                return ClusteringStats(
                    run_id=run_id, chunks_total=len(rows), skipped_reason=reason
                )

            result = await reduce_and_cluster_task(
                [row.embedding for row in rows], config, opik_trace_headers=headers
            )

            sizes = cluster_sizes(result.labels)
            centroids = cluster_centroids_2d(result.coords, result.labels)
            noise = noise_count(result.labels)
            clusters = _build_cluster_infos(sizes=sizes, centroids=centroids)
            await write_clustering_run_task(
                client,
                database,
                user_id,
                run_id=run_id,
                chunk_ids=[row.chunk_id for row in rows],
                labels=result.labels,
                coords=result.coords,
                clusters=clusters,
                now=datetime.now(UTC),
                config_fingerprint=fingerprint,
                opik_trace_headers=headers,
            )

            if not clusters:
                log.warning(
                    "0 clusters found — all %d chunks are noise; lower "
                    "memory.clustering.hdbscan.min_cluster_size",
                    len(rows),
                )
            log.info(
                "clustering run %s: %d clusters, %d chunks, %d noise",
                run_id,
                len(clusters),
                len(rows) - noise,
                noise,
            )
            return ClusteringStats(
                run_id=run_id,
                chunks_total=len(rows),
                clustered=len(rows) - noise,
                noise=noise,
                clusters=len(clusters),
            )
    finally:
        flush_opik()
