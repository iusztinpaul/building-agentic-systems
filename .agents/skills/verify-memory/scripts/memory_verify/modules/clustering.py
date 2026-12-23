"""``clustering`` (opt-in) — the embedding map exists and is cached."""

from memory_verify.context import VerifyContext
from memory_verify.runs import run_offline
from memory_verify.types import Checks, ModuleSpec, Phase


async def check(ctx: VerifyContext, checks: Checks) -> None:
    memory = ctx.db["memory"]
    clusters = await ctx.db["memory_clusters"].count_documents({"user_id": ctx.user_id})
    checks.expect("clusters stored", clusters >= 1, f"{clusters} cluster row(s)")
    base = {"user_id": ctx.user_id, "type": "chunk", "subtype": "child"}
    children = await memory.count_documents(base)
    unmapped = await memory.count_documents(
        {**base, "$or": [{"cluster_id": None}, {"viz": None}]}
    )
    checks.expect(
        "every child mapped",
        children > 0 and unmapped == 0,
        f"{unmapped}/{children} without cluster_id/viz",
    )


async def mutate(ctx: VerifyContext, checks: Checks) -> None:
    """A second clustering run over an unchanged corpus must be a cache hit."""

    before = await ctx.db["memory_clusters"].count_documents({"user_id": ctx.user_id})
    state, _since, _records = await run_offline(ctx.user_id, "", {Phase.CLUSTERING})
    after = await ctx.db["memory_clusters"].count_documents({"user_id": ctx.user_id})
    checks.expect("re-cluster run completed", state == "Completed", state)
    checks.expect("clustering cached", before == after, f"clusters {before} -> {after}")


SPEC = ModuleSpec(
    name="clustering",
    needs=frozenset({Phase.DATA, Phase.EXTRACTION, Phase.INDEXING, Phase.CLUSTERING}),
    default=False,
    check=check,
    mutate=mutate,
)
