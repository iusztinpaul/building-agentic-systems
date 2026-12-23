"""``storage`` — vectors and search indexes are stored the way retrieval needs them."""

from bson import Binary

from memory_verify.context import VerifyContext
from memory_verify.runs import run_offline
from memory_verify.types import Checks, ModuleSpec, Phase
from tree.entities.memory import STORED_VECTOR_QUERY
from tree.memory.rag.indexing import (
    TEXT_SEARCH_INDEX_NAME,
    VECTOR_INDEX_NAME,
    _backfill_filter,
    _embeddable_row_clause,
)


async def check(ctx: VerifyContext, checks: Checks) -> None:
    memory = ctx.db["memory"]
    dims = ctx.embedding_model.dimensions
    indexes = {
        ix["name"]: ix for ix in await (await memory.list_search_indexes()).to_list()
    }

    vector = indexes.get(VECTOR_INDEX_NAME)
    if checks.expect(f"{VECTOR_INDEX_NAME} exists", vector is not None):
        fields = (vector.get("latestDefinition") or vector.get("definition") or {}).get(
            "fields", []
        )
        vec_fields = [f for f in fields if f.get("type") == "vector"]
        live_dims = vec_fields[0].get("numDimensions") if vec_fields else None
        checks.expect(
            f"{VECTOR_INDEX_NAME} dimensions",
            live_dims == dims,
            f"live {live_dims}, model {dims}",
        )
        checks.expect(
            f"{VECTOR_INDEX_NAME} filter paths",
            any(f.get("type") == "filter" for f in fields),
            f"{len(fields) - len(vec_fields)} filter field(s)",
        )
        checks.expect(
            f"{VECTOR_INDEX_NAME} queryable",
            vector.get("queryable", True) is not False,
            f"status {vector.get('status', 'n/a (local mongot)')}",
        )
    text = indexes.get(TEXT_SEARCH_INDEX_NAME)
    if checks.expect(f"{TEXT_SEARCH_INDEX_NAME} exists", text is not None):
        checks.expect(
            f"{TEXT_SEARCH_INDEX_NAME} queryable",
            text.get("queryable", True) is not False,
            f"status {text.get('status', 'n/a (local mongot)')}",
        )
    classic = {ix["name"] for ix in await (await memory.list_indexes()).to_list()}
    checks.expect(
        "no legacy text_index", "text_index" not in classic, "ADR-015 retired it"
    )

    doc_indexes = {
        ix["name"] for ix in await (await ctx.db["documents"].list_indexes()).to_list()
    }
    checks.expect(
        "documents natural-key index",
        "user_source_uri_unique" in doc_indexes,
        "(user_id, source_uri) unique — ADR-010",
    )

    expected_bytes = 4 * dims + 2
    base = {
        "user_id": ctx.user_id,
        "kind": "node",
        "$or": _embeddable_row_clause(ctx.mode),
    }
    total = await memory.count_documents(base)
    missing = await memory.count_documents({**base, "embedding": None})
    checks.expect(
        "every embeddable row has a vector",
        total > 0 and missing == 0,
        f"{missing}/{total} without",
    )
    sample = await memory.find(
        {**base, "embedding": STORED_VECTOR_QUERY}, {"embedding": 1}
    ).to_list(50)
    wrong = [
        len(r["embedding"])
        for r in sample
        if not isinstance(r["embedding"], Binary)
        or len(r["embedding"]) != expected_bytes
    ]
    checks.expect(
        "vector encoding",
        bool(sample) and not wrong,
        f"float32 binData of {expected_bytes} bytes for {dims} dims; wrong sizes {wrong[:3]}",
    )
    stray = await memory.count_documents(
        {
            "user_id": ctx.user_id,
            "embedding": STORED_VECTOR_QUERY,
            "$or": [{"type": "document"}, {"type": "chunk", "subtype": "parent"}],
        }
    )
    checks.expect("no vectors on parents or documents", stray == 0, f"{stray} row(s)")


async def mutate(ctx: VerifyContext, checks: Checks) -> None:
    """Re-run indexing alone: it must find nothing to embed and leave the counts as they were."""

    memory = ctx.db["memory"]
    pending = await memory.count_documents(_backfill_filter(ctx.user_id))
    checks.expect(
        "nothing left to embed",
        pending == 0,
        f"{pending} row(s) match the indexer's backfill filter after indexing",
    )
    query = {"user_id": ctx.user_id, "embedding": STORED_VECTOR_QUERY}
    before = await memory.count_documents(query)
    state, _since, records = await run_offline(ctx.user_id, "", {Phase.INDEXING})
    after = await memory.count_documents(query)
    checks.expect("re-index run completed", state == "Completed", state)
    checks.expect(
        "indexing idempotent", before == after, f"embedded rows {before} -> {after}"
    )


SPEC = ModuleSpec(
    name="storage",
    needs=frozenset({Phase.DATA, Phase.EXTRACTION, Phase.INDEXING}),
    check=check,
    mutate=mutate,
)
