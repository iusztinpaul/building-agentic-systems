"""``retrieval`` — the functions MCP calls find the right documents, in-process.

A few golden queries (``verify.golden_queries``) must put their document in the
top ``verify.top_k_hit``; a nonsense query must answer ``nothing_found``. Ranking
quality beyond that is the evals' job.
"""

import time

from memory_verify.config import verify_config
from memory_verify.context import VerifyContext
from memory_verify.metrics import median_ms
from memory_verify.types import Checks, ModuleSpec, Phase
from tree.entities.documents import Document, SourceType
from tree.memory.graph.retrieval import query_memory, ranked_rows
from tree.memory.rag.retrieval import retrieve_parents
from tree.memory.rag.types import RetrievalResult

_TOP_K = 10


async def _search(ctx: VerifyContext, query: str) -> RetrievalResult:
    return await retrieve_parents(
        ctx.client, ctx.database, query, ctx.embedding_model, ctx.user_id, top_k=_TOP_K
    )


async def check(ctx: VerifyContext, checks: Checks) -> None:
    cfg = verify_config
    stored = {
        doc.source_uri
        for doc in await Document.find(
            {"user_id": ctx.user_id, "source_type": {"$ne": SourceType.LATENT}}
        ).to_list()
    }
    last: RetrievalResult | None = None

    for golden in cfg.golden_queries:
        name = f"golden: {golden.query}"
        target = ctx.expected_uris.get(golden.expect_uri)
        if target is None:
            checks.skip(name, f"{golden.expect_uri} is not in the corpus")
            continue
        if target not in stored:
            checks.skip(name, "its document was not ingested (see data)")
            continue
        samples: list[float] = []
        for _ in range(cfg.query_repeats):
            started = time.perf_counter()
            last = await _search(ctx, golden.query)
            samples.append(time.perf_counter() - started)
        ctx.metrics.query_median_ms[golden.query] = median_ms(samples)
        ranked = [p.document.source_uri for p in last.parents]
        rank = ranked.index(target) + 1 if target in ranked else None
        checks.expect(
            name,
            last.outcome == "found" and rank is not None and rank <= cfg.top_k_hit,
            f"rank {rank or 'not in top ' + str(_TOP_K)} (need ≤ {cfg.top_k_hit}), "
            f"outcome {last.outcome}",
        )

    if last is not None:
        checks.expect(
            "search_mode hybrid", last.search_mode == "hybrid", last.search_mode
        )
        malformed = [
            p.parent_id
            for p in last.parents
            if not p.content
            or not p.document.source_uri
            or not p.matched_children
            or not isinstance(p.heading_path, list)
        ]
        checks.expect(
            "parent shape",
            bool(last.parents) and not malformed,
            f"{len(last.parents)} parents; {len(malformed)} missing content / document / "
            "matched_children / heading_path",
        )

    nonsense = await _search(ctx, cfg.nonsense_query)
    checks.expect(
        "nonsense → nothing_found",
        nonsense.outcome == "nothing_found" and not nonsense.parents,
        f"outcome {nonsense.outcome}, {len(nonsense.parents)} parents",
    )

    if ctx.mode == "graphrag" and cfg.golden_queries:
        result = await query_memory(
            ctx.client,
            ctx.database,
            cfg.golden_queries[0].query,
            ctx.embedding_model,
            ctx.user_id,
            top_k=_TOP_K,
        )
        rows = ranked_rows(result)
        checks.expect(
            "graphrag: graph query returns rows",
            bool(rows) and all("_id" in row for row in rows),
            f"{len(result.nodes)} nodes, {len(result.edges)} edges",
        )


SPEC = ModuleSpec(
    name="retrieval",
    needs=frozenset({Phase.DATA, Phase.EXTRACTION, Phase.INDEXING}),
    check=check,
)
