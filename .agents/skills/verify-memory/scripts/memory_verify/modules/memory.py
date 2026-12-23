"""``memory`` — the memory pipeline turned each Document into a sound ``memory`` tree.

Both modes: one ``document`` row per Document, parents under it, children under
parents, no orphans, no pending Documents. ``rag``: no edges, no entities.
``graphrag``: entities and edges of registered types with no dangling endpoint —
judged across the corpus, since extraction is an LLM (a per-document miss warns).
"""

from collections import Counter

from memory_verify.context import VerifyContext
from memory_verify.types import Checks, ModuleSpec, Phase
from tree.entities.documents import Document, SourceType
from tree.entities.memory import build_rag_row_id
from tree.entities.ontology import EDGE_REGISTRY, NODE_REGISTRY
from tree.memory.graph.sharding import _resolve_pending_document_ids
from tree.memory.rag.load import document_row_id

_STRUCTURAL_TYPES = {"document", "chunk"}


async def check(ctx: VerifyContext, checks: Checks) -> None:
    memory = ctx.db["memory"]
    rows = await memory.find(
        {"user_id": ctx.user_id},
        {"embedding": 0, "properties.content": 0},
    ).to_list()
    nodes = [r for r in rows if r.get("kind") == "node"]
    edges = [r for r in rows if r.get("kind") == "edge"]
    by_id = {r["_id"]: r for r in nodes}

    docs = await Document.find(
        {"user_id": ctx.user_id, "source_type": {"$ne": SourceType.LATENT}}
    ).to_list()
    corpus_uris = set(ctx.expected_uris.values())
    corpus_docs = [
        d for d in docs if d.source_uri in corpus_uris or d.source_type in ctx.fan_out
    ]

    parents = [
        r for r in nodes if r.get("type") == "chunk" and r.get("subtype") == "parent"
    ]
    children = [
        r for r in nodes if r.get("type") == "chunk" and r.get("subtype") == "child"
    ]
    children_per_parent = Counter(c.get("parent_id") for c in children)
    parents_per_doc = Counter(p.get("parent_id") for p in parents)

    for doc in corpus_docs:
        row_id = document_row_id(ctx.user_id, doc.source_uri)
        row = by_id.get(row_id)
        n_parents = parents_per_doc.get(row_id, 0)
        doc_parents = [p for p in parents if p.get("parent_id") == row_id]
        childless = [
            p["_id"] for p in doc_parents if children_per_parent.get(p["_id"], 0) == 0
        ]
        problems = []
        if row is None:
            problems.append("no document row")
        if n_parents == 0:
            problems.append("no parent chunks")
        if childless:
            problems.append(f"{len(childless)} parent(s) without children")
        if any("heading_path" not in p.get("properties", {}) for p in doc_parents):
            problems.append("parent without heading_path")
        checks.expect(
            f"tree: {doc.title or doc.source_uri}",
            not problems,
            "; ".join(problems)
            or f"{n_parents} parents, "
            f"{sum(children_per_parent.get(p['_id'], 0) for p in doc_parents)} children",
        )

    orphans = [c["_id"] for c in children if c.get("parent_id") not in by_id]
    orphans += [p["_id"] for p in parents if p.get("parent_id") not in by_id]
    checks.expect(
        "no orphan chunks", not orphans, f"{len(orphans)} orphan(s), e.g. {orphans[:2]}"
    )

    bad_ids = [
        r["_id"] for r in parents + children if r["_id"] != _expected_id(ctx, r, by_id)
    ]
    checks.expect(
        "row id format",
        not bad_ids,
        f"{len(bad_ids)} id(s) not {{user_id}}:chunk:{{source_uri}}:p{{i}}[:c{{j}}], "
        f"e.g. {bad_ids[:2]}",
    )

    pending = await _resolve_pending_document_ids(database=ctx.db, user_id=ctx.user_id)
    checks.expect("no pending documents", not pending, f"{len(pending)} pending")

    entities = [r for r in nodes if r.get("type") not in _STRUCTURAL_TYPES]
    if ctx.mode == "rag":
        checks.expect("rag: no edges", not edges, f"{len(edges)} edge row(s)")
        checks.expect(
            "rag: no entities", not entities, f"{len(entities)} entity row(s)"
        )
        return

    _check_graph(ctx, checks, nodes, edges, entities, by_id, corpus_docs)


def _expected_id(ctx: VerifyContext, row: dict, by_id: dict[str, dict]) -> str | None:
    """Rebuild a chunk row's ``_id`` with the helper that created it (ADR-010)."""

    source_uri = row.get("properties", {}).get("source_uri")
    if source_uri is None:
        return None
    if row.get("subtype") == "parent":
        return build_rag_row_id(
            ctx.user_id, "chunk", source_uri, row.get("chunk_index")
        )
    parent = by_id.get(row.get("parent_id"))
    if parent is None:
        return None
    return build_rag_row_id(
        ctx.user_id,
        "chunk",
        source_uri,
        parent.get("chunk_index"),
        row.get("chunk_index"),
    )


def _check_graph(
    ctx: VerifyContext,
    checks: Checks,
    nodes: list[dict],
    edges: list[dict],
    entities: list[dict],
    by_id: dict[str, dict],
    corpus_docs: list[Document],
) -> None:
    checks.expect(
        "graphrag: entities extracted", bool(entities), f"{len(entities)} entities"
    )
    bad_types = sorted({r.get("type") for r in entities} - set(NODE_REGISTRY))
    checks.expect(
        "graphrag: entity types registered",
        not bad_types,
        f"unregistered: {bad_types}" if bad_types else "",
    )
    has_self = f"{ctx.user_id}:person:self" in by_id
    checks.expect(
        "graphrag: person:self",
        has_self,
        "" if has_self else "the user's self node is missing",
    )
    bad_edge_types = sorted({r.get("type") for r in edges} - set(EDGE_REGISTRY))
    checks.expect(
        "graphrag: edge types registered",
        not bad_edge_types,
        f"unregistered: {bad_edge_types}" if bad_edge_types else "",
    )
    dangling = [
        r["_id"]
        for r in edges
        if r.get("source_node_id") not in by_id or r.get("target_node_id") not in by_id
    ]
    checks.expect(
        "graphrag: no dangling edges",
        not dangling,
        f"{len(dangling)} dangling, e.g. {dangling[:2]}",
    )
    mentions = [r for r in edges if r.get("type") == "mentions"]
    checks.expect(
        "graphrag: mentions edges", bool(mentions), f"{len(mentions)} mentions edges"
    )

    for doc in corpus_docs:
        cited_by = sum(1 for r in entities if doc.id in (r.get("sources") or []))
        checks.expect(
            f"graphrag: entities from {doc.title or doc.source_uri}",
            cited_by > 0,
            f"{cited_by} entities"
            if cited_by
            else "no entity cites this document (LLM-dependent)",
            warn=True,
        )


SPEC = ModuleSpec(
    name="memory",
    needs=frozenset({Phase.DATA, Phase.EXTRACTION}),
    check=check,
)
