"""Dream consolidation flows.

They find the duplicate nodes that parallel ingestion missed, then merge
them or flag them for review.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from beanie import PydanticObjectId
from prefect import flow, get_run_logger, task
from prefect.cache_policies import NO_CACHE
from prefect.context import get_run_context

from tree.config.app_config import load_app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.memory import (
    MEMORY_COLLECTION,
    STORED_VECTOR_QUERY,
    EdgeType,
    NodeType,
    from_stored_vector,
)
from tree.entities.ontology import NODE_REGISTRY
from tree.entities.users import select_active_user_ids
from tree.memory.graph.consolidation.meta_state import load_watermark, record_dream_run
from tree.memory.graph.add_entity import _upsert_pending_same_as_edge
from tree.memory.graph.dedup import (
    DeduplicationConfig,
    MergeStrategy,
    decide_from_candidates,
    dedupe_entity,
)
from tree.memory.graph.preference_supersession import resolve_supersessions
from tree.memory.graph.review.core import review_duplicate
from tree.memory.graph.review.types import ReviewDecision
from tree.memory.graph.types import (
    ChunkedDocument,
    ExtractedNode,
    ExtractionResult,
    RawExtraction,
)
from tree.models.get_model import (
    get_llm,
    get_search_embedding_model,
    prewarm_models,
)
from tree.config.constants import TAGS_INGESTION_BATCH
from tree.observability import (
    configure_opik,
    flush_opik,
    get_distributed_trace_headers,
    pipeline_metadata,
    span,
    tracked_span,
)

_DREAM_TAGS = TAGS_INGESTION_BATCH
_DREAM_METADATA = pipeline_metadata("dream")

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase

logger = logging.getLogger(__name__)


_STRUCTURAL_NODE_TYPES: frozenset[str] = frozenset({"document", "chunk"})


def _get_run_logger() -> logging.Logger:
    """Return the Prefect run logger, or the module logger outside a flow run.

    Unit tests call the helpers outside a flow run and read the logs from
    ``caplog``.
    """

    try:
        return get_run_logger()  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return logger


def _current_flow_run_id() -> str | None:
    try:
        ctx = get_run_context()
    except Exception:  # noqa: BLE001
        return None
    flow_run = getattr(ctx, "flow_run", None)
    if flow_run is None:
        return None
    return str(flow_run.id)


def _live_app_config() -> Any:
    """Reload the config so that an override applies without a restart."""

    return load_app_config()


def _build_dedup_config() -> DeduplicationConfig:
    """Build the dedup config from ``extraction.dedup``.

    The sweep and the inline write path share these thresholds.
    """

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


def _partition_node_types() -> list[NodeType]:
    """Return the node types to sweep.

    Document and chunk rows are structural and are never merged. A
    registered type that ``NodeType`` lacks is skipped.
    """

    out: list[NodeType] = []
    for name in NODE_REGISTRY:
        if name in _STRUCTURAL_NODE_TYPES:
            continue
        try:
            out.append(NodeType(name))
        except ValueError:
            continue
    return out


@dataclass(frozen=True)
class DreamPair:
    """One duplicate pair to merge or flag.

    ``id1 < id2``, so each unordered pair has one form. ``driving_id`` is the
    node changed since the last run, and ``matched_id`` is its twin.
    ``action`` is ``"merged"`` or ``"flagged"``.
    """

    driving_id: str
    matched_id: str
    id1: str
    id2: str
    entity_type: NodeType
    action: str
    similarity_score: float
    match_type: str
    driving_name: str
    matched_name: str


@dataclass
class DreamStats:
    partitions: int = 0
    nodes_driven: int = 0
    pairs_examined: int = 0
    auto_merged: int = 0
    flagged: int = 0
    skipped_existing_same_as: int = 0
    cap_hit: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "partitions": self.partitions,
            "nodes_driven": self.nodes_driven,
            "pairs_examined": self.pairs_examined,
            "auto_merged": self.auto_merged,
            "flagged": self.flagged,
            "skipped_existing_same_as": self.skipped_existing_same_as,
            "cap_hit": self.cap_hit,
        }


@dataclass
class DreamReport:
    """Result of one ``dream_consolidation`` run.

    On a dry run, ``pairs`` holds the decisions that a real run would apply.
    """

    user_id: PydanticObjectId
    dry_run: bool
    run_start: datetime
    last_run_at: datetime
    pairs: list[DreamPair] = field(default_factory=list)
    stats: DreamStats = field(default_factory=DreamStats)
    watermark_advanced: bool = False


def _ordered(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


async def _same_as_edge_exists(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    node_a: str,
    node_b: str,
) -> bool:
    """Return whether a SAME_AS edge of any status joins the two nodes.

    The sweep skips such pairs. A confirmed pair is already merged, a pending
    pair is already queued for review, and a rejected pair is a human
    decision that must stand.
    """

    collection = database[MEMORY_COLLECTION]
    existing = await collection.find_one(
        {
            "user_id": user_id,
            "kind": "edge",
            "type": EdgeType.SAME_AS.value,
            "$or": [
                {"source_node_id": node_a, "target_node_id": node_b},
                {"source_node_id": node_b, "target_node_id": node_a},
            ],
        },
        {"_id": 1},
    )
    return existing is not None


async def _iter_driving_nodes(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    entity_type: NodeType,
    last_run_at: datetime,
) -> list[dict[str, Any]]:
    """Fetch the nodes of one type that changed since the last run.

    Only this query filters by watermark. ``dedupe_entity`` searches the full
    graph, because a new node must still find its older twin.
    """

    collection = database[MEMORY_COLLECTION]
    cursor = collection.find(
        {
            "user_id": user_id,
            "kind": "node",
            "type": entity_type.value,
            "merged_into": {"$in": [None, "", False]},
            "embedding": STORED_VECTOR_QUERY,
            "updated_at": {"$gt": last_run_at},
        }
    )
    return [doc async for doc in cursor]


@tracked_span("_collect_dream_candidates", tags=_DREAM_TAGS)
async def _collect_dream_candidates(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    last_run_at: datetime,
    dedup_config: DeduplicationConfig,
    max_pairs: int,
    opik_trace_headers: dict[str, str] | None = None,
) -> tuple[list[DreamPair], DreamStats]:
    """Compare every changed node with the full graph and collect duplicates.

    The sweep reuses the stored embeddings and writes nothing.
    ``dedupe_entity`` returns the node itself as a candidate, so the tier is
    decided again without it. Two changed nodes can find each other, and
    ``seen`` keeps that pair from being processed twice.
    """

    log = _get_run_logger()
    pairs: list[DreamPair] = []
    stats = DreamStats()
    seen: set[tuple[str, str]] = set()

    for entity_type in _partition_node_types():
        if stats.cap_hit:
            break
        driving_nodes = await _iter_driving_nodes(
            database=database,
            user_id=user_id,
            entity_type=entity_type,
            last_run_at=last_run_at,
        )
        if not driving_nodes:
            continue
        stats.partitions += 1

        for node in driving_nodes:
            if len(pairs) >= max_pairs:
                stats.cap_hit = True
                break

            self_id = str(node["_id"])
            embedding = from_stored_vector(node.get("embedding"))
            if not embedding:
                continue

            stats.nodes_driven += 1

            raw = await dedupe_entity(
                database=database,
                user_id=user_id,
                name=str(node.get("name") or self_id),
                entity_type=entity_type,
                embedding=embedding,
                config=dedup_config,
                incoming_node_id=self_id,
            )
            if raw.action == "none":
                continue

            decision = decide_from_candidates(
                name=str(node.get("name") or self_id),
                candidates=raw.candidates,
                config=dedup_config,
                exclude_ids={self_id},
            )
            if decision.action == "none" or decision.matched_node_id is None:
                continue

            matched_id = decision.matched_node_id
            if matched_id == self_id:
                continue

            id1, id2 = _ordered(self_id, matched_id)
            pair_key = (id1, id2)
            if pair_key in seen:
                continue
            seen.add(pair_key)
            stats.pairs_examined += 1

            if await _same_as_edge_exists(
                database=database,
                user_id=user_id,
                node_a=id1,
                node_b=id2,
            ):
                stats.skipped_existing_same_as += 1
                continue

            pair = DreamPair(
                driving_id=self_id,
                matched_id=matched_id,
                id1=id1,
                id2=id2,
                entity_type=entity_type,
                action=decision.action,
                similarity_score=decision.similarity_score,
                match_type=decision.match_type or "embedding",
                driving_name=str(node.get("name") or self_id),
                matched_name=str(decision.matched_node_name or matched_id),
            )
            pairs.append(pair)
            if decision.action == "merged":
                stats.auto_merged += 1
            elif decision.action == "flagged":
                stats.flagged += 1

    log.info(
        "dream sweep: partitions=%d nodes_driven=%d pairs_examined=%d "
        "auto_merged=%d flagged=%d skipped_existing_same_as=%d cap_hit=%s",
        stats.partitions,
        stats.nodes_driven,
        stats.pairs_examined,
        stats.auto_merged,
        stats.flagged,
        stats.skipped_existing_same_as,
        stats.cap_hit,
    )
    return pairs, stats


async def _apply_dream_decisions(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    pairs: list[DreamPair],
    dry_run: bool,
) -> None:
    """Write a pending SAME_AS edge per pair, then confirm the merged pairs.

    ``review_duplicate`` only acts on an existing edge, so the edge is written
    first. Flagged pairs stay pending in the human review queue.
    """

    log = _get_run_logger()
    if dry_run:
        log.info("dream apply: dry_run=True — %d pair(s), no writes", len(pairs))
        return

    now = datetime.now(tz=UTC)
    for pair in pairs:
        await _upsert_pending_same_as_edge(
            collection=database[MEMORY_COLLECTION],
            user_id=user_id,
            source_node_id=pair.id1,
            source_type=pair.entity_type,
            target_node_id=pair.id2,
            target_type=pair.entity_type,
            confidence=pair.similarity_score,
            match_type=pair.match_type,
            now=now,
        )
        if pair.action == "merged":
            await review_duplicate(
                database,
                user_id=user_id,
                source_node_id=pair.id1,
                target_node_id=pair.id2,
                decision=ReviewDecision.CONFIRM,
                reviewed_by="dream",
            )

    log.info(
        "dream apply: merged=%d flagged=%d written",
        sum(1 for p in pairs if p.action == "merged"),
        sum(1 for p in pairs if p.action == "flagged"),
    )


_SUPERSESSION_NODE_TYPES: tuple[NodeType, ...] = (NodeType.PREFERENCE, NodeType.FACT)


async def _iter_supersession_driving_nodes(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    last_run_at: datetime,
) -> list[dict[str, Any]]:
    """Fetch the current preferences and facts that changed since the last run.

    The judge only makes sense for these two types. It reads the statement
    text, so a node without an embedding qualifies too.
    """

    collection = database[MEMORY_COLLECTION]
    out: list[dict[str, Any]] = []
    for entity_type in _SUPERSESSION_NODE_TYPES:
        cursor = collection.find(
            {
                "user_id": user_id,
                "kind": "node",
                "type": entity_type.value,
                "merged_into": {"$in": [None, "", False]},
                "updated_at": {"$gt": last_run_at},
                "$or": [
                    {"valid_until": {"$exists": False}},
                    {"valid_until": None},
                ],
            }
        )
        out.extend([doc async for doc in cursor])
    return out


def _stored_node_to_extracted(doc: dict[str, Any]) -> ExtractedNode:
    """Adapt a stored node to the input shape of ``resolve_supersessions``.

    The resolver rebuilds the node ``_id`` from the name and type. The result
    equals the stored ``_id``, so the resolver never compares a node with
    itself.
    """

    return ExtractedNode(
        name=str(doc.get("name") or ""),
        type=NodeType(doc["type"]),
        subtype=doc.get("subtype"),
        properties=dict(doc.get("properties") or {}),
    )


async def _supersession_sweep(
    *,
    database: AsyncDatabase,
    user_id: PydanticObjectId,
    last_run_at: datetime,
    dry_run: bool,
) -> None:
    """Run the LLM contradiction judge over the changed preferences and facts.

    A dry run skips the whole sweep, because the resolver writes while it
    judges. The models are built and warmed only when there are nodes to
    judge, so an empty sweep never wakes a GPU.
    """

    log = _get_run_logger()
    if dry_run:
        log.info("dream supersession: dry_run=True — skipping (no LLM, no writes)")
        return

    driving_nodes = await _iter_supersession_driving_nodes(
        database=database,
        user_id=user_id,
        last_run_at=last_run_at,
    )
    if not driving_nodes:
        log.info("dream supersession: no delta preference/fact nodes — nothing to do")
        return

    llm = get_llm()
    embedding_model = get_search_embedding_model()

    await prewarm_models(llm, embedding_model)

    raws = [
        RawExtraction(
            document_id="dream",
            source_uri="dream://supersession",
            chunked=ChunkedDocument(
                document_id="dream",
                source_uri="dream://supersession",
                source_type="dream",
            ),
            extracted=ExtractionResult(nodes=[_stored_node_to_extracted(doc)]),
        )
        for doc in driving_nodes
    ]

    decisions = await resolve_supersessions(
        database=database,
        user_id=user_id,
        llm=llm,
        embedding_model=embedding_model,
        raws=raws,
    )
    superseded = sum(1 for d in decisions if d.superseded)
    log.info(
        "dream supersession: driving=%d decisions=%d superseded=%d",
        len(driving_nodes),
        len(decisions),
        superseded,
    )


sweep_node_duplicates = task(
    _collect_dream_candidates,
    name="dream-sweep-node-duplicates",
    cache_policy=NO_CACHE,
    retries=1,
)

apply_dream_decisions = task(
    _apply_dream_decisions,
    name="dream-apply-decisions",
    cache_policy=NO_CACHE,
    retries=2,
    retry_delay_seconds=10,
)


@flow(name="dream-consolidation", log_prints=True)
async def dream_consolidation(
    user_id: PydanticObjectId,
    *,
    dry_run: bool | None = None,
    opik_trace_headers: dict[str, str] | None = None,
) -> DreamReport:
    """Merge or flag the duplicates among one user's recently changed nodes.

    Args:
        dry_run: Report the decisions and write nothing. ``None`` falls back
            to ``dream.dry_run`` in the config.
        opik_trace_headers: Headers of the parent trace. ``None`` starts a
            new trace.
    """

    configure_opik()
    try:
        with span(
            "dream-consolidation",
            tags=_DREAM_TAGS,
            trace_headers=opik_trace_headers,
            metadata=_DREAM_METADATA,
        ):
            return await _run_dream_body(user_id=user_id, dry_run=dry_run)
    finally:
        flush_opik()


async def _run_dream_body(
    *,
    user_id: PydanticObjectId,
    dry_run: bool | None,
) -> DreamReport:
    """Run the consolidation inside the root Opik span of the flow.

    The trace headers go to the sweep task so that its span nests under that
    root span.
    """

    log = _get_run_logger()
    headers = get_distributed_trace_headers()
    app_cfg = _live_app_config()
    dream_cfg = app_cfg.dream
    effective_dry_run = dream_cfg.dry_run if dry_run is None else dry_run
    dedup_config = _build_dedup_config()

    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = client[settings.mongo.mongo_initdb_database]

    run_start = datetime.now(tz=UTC)
    watermark = await load_watermark(database=database, user_id=user_id)
    last_run_at = watermark.last_run_at
    log.info(
        "dream_consolidation: user_id=%s dry_run=%s last_run_at=%s run_start=%s",
        user_id,
        effective_dry_run,
        last_run_at.isoformat(),
        run_start.isoformat(),
    )

    if not dream_cfg.enabled:
        log.info("dream_consolidation: disabled via app_config.dream.enabled=False")
        return DreamReport(
            user_id=user_id,
            dry_run=effective_dry_run,
            run_start=run_start,
            last_run_at=last_run_at,
        )

    pairs, stats = await sweep_node_duplicates(
        database=database,
        user_id=user_id,
        last_run_at=last_run_at,
        dedup_config=dedup_config,
        max_pairs=dream_cfg.max_pairs,
        opik_trace_headers=headers,
    )

    await apply_dream_decisions(
        database=database,
        user_id=user_id,
        pairs=pairs,
        dry_run=effective_dry_run,
    )

    if dream_cfg.enable_supersession_judge:
        await _supersession_sweep(
            database=database,
            user_id=user_id,
            last_run_at=last_run_at,
            dry_run=effective_dry_run,
        )

    watermark_advanced = False
    if not effective_dry_run:
        await record_dream_run(
            database=database,
            user_id=user_id,
            run_start=run_start,
            last_run_id=_current_flow_run_id(),
            last_stats=stats.as_dict(),
        )
        watermark_advanced = True
        log.info(
            "dream_consolidation: watermark advanced to run_start=%s",
            run_start.isoformat(),
        )
    else:
        log.info("dream_consolidation: dry_run — watermark NOT advanced")

    return DreamReport(
        user_id=user_id,
        dry_run=effective_dry_run,
        run_start=run_start,
        last_run_at=last_run_at,
        pairs=pairs,
        stats=stats,
        watermark_advanced=watermark_advanced,
    )


@dataclass
class FanOutStats:
    """User counts of one fan-out.

    ``failures`` maps the id of a failed user to its exception message.
    """

    users_total: int = 0
    succeeded: int = 0
    failed: int = 0
    enabled: bool = True
    failures: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "users_total": self.users_total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "enabled": self.enabled,
            "failures": self.failures,
        }


_select_active_user_ids = select_active_user_ids


async def _fan_out_dreams(
    *,
    user_ids: list[PydanticObjectId],
    dry_run: bool | None,
    runner: Any,
    opik_trace_headers: dict[str, str] | None = None,
) -> FanOutStats:
    """Run ``runner`` once per user and isolate the failure of each user.

    ``runner`` is a parameter so that unit tests can pass a fake.
    """

    log = _get_run_logger()
    stats = FanOutStats(users_total=len(user_ids))
    runner_kwargs: dict[str, Any] = {}
    if opik_trace_headers is not None:
        runner_kwargs["opik_trace_headers"] = opik_trace_headers
    for user_id in user_ids:
        try:
            await runner(user_id=user_id, dry_run=dry_run, **runner_kwargs)
        except Exception as exc:  # noqa: BLE001
            stats.failed += 1
            stats.failures[str(user_id)] = str(exc)
            log.error(
                "dream fan-out: user_id=%s FAILED (isolated): %s",
                user_id,
                exc,
                exc_info=True,
            )
            continue
        stats.succeeded += 1
    log.info(
        "dream fan-out: users_total=%d succeeded=%d failed=%d",
        stats.users_total,
        stats.succeeded,
        stats.failed,
    )
    return stats


@flow(name="dream-consolidation-all-users", log_prints=True)
async def dream_consolidation_all_users() -> FanOutStats:
    """Run ``dream_consolidation`` for every active user.

    A scheduled deployment cannot supply a ``user_id``, so this flow lists the
    users. It also holds the only **Memory mode** check. The per-user flow has
    none.
    """

    log = _get_run_logger()
    configure_opik()
    app_cfg = _live_app_config()
    dream_cfg = app_cfg.dream

    if not dream_cfg.enabled:
        log.info(
            "dream_consolidation_all_users: disabled via "
            "app_config.dream.enabled=False — zero per-user dreams"
        )
        return FanOutStats(enabled=False)

    if app_cfg.memory.mode != "graphrag":
        log.info(
            "dream_consolidation_all_users: skipped — memory.mode=%s has no "
            "entity nodes to consolidate (ADR-006)",
            app_cfg.memory.mode,
        )
        return FanOutStats(enabled=False)

    try:
        with span(
            "dream-consolidation-all-users",
            tags=_DREAM_TAGS,
            metadata=_DREAM_METADATA,
        ):
            headers = get_distributed_trace_headers()
            client = await init_mongodb(
                settings.mongo.mongo_uri.get_secret_value(),
                settings.mongo.mongo_initdb_database,
            )
            database = client[settings.mongo.mongo_initdb_database]

            user_ids = await _select_active_user_ids(database=database)
            log.info(
                "dream_consolidation_all_users: %d active user(s) to fan out "
                "(dry_run=%s)",
                len(user_ids),
                dream_cfg.dry_run,
            )

            return await _fan_out_dreams(
                user_ids=user_ids,
                dry_run=dream_cfg.dry_run,
                runner=dream_consolidation,
                opik_trace_headers=headers,
            )
    finally:
        flush_opik()
