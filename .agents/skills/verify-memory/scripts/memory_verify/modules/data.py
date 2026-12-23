"""``data`` — the data pipeline wrote one well-formed Document per corpus entry."""

from memory_verify.config import verify_config
from memory_verify.context import VerifyContext, stored_source_type
from memory_verify.types import Checks, ModuleSpec, Phase
from tree.entities.documents import Document, SourceType


async def check(ctx: VerifyContext, checks: Checks) -> None:
    cfg = verify_config
    docs = await Document.find({"user_id": ctx.user_id}).to_list()
    by_uri = {doc.source_uri: doc for doc in docs}

    found = 0
    for entry in ctx.corpus:
        uri = ctx.expected_uris[entry.uri]
        doc = by_uri.get(uri)
        label = f"{entry.type} {entry.uri}"
        if doc is None or doc.source_type == SourceType.LATENT:
            checks.expect(f"ingested: {label}", False, f"no Document for {uri}")
            continue
        found += 1
        problems = []
        if doc.source_type != stored_source_type(entry):
            problems.append(f"source_type {doc.source_type}")
        if doc.ingest_error:
            problems.append(f"ingest_error {doc.ingest_error[:120]}")
        if not (doc.title or "").strip():
            problems.append("empty title")
        if len(doc.content or "") < cfg.min_document_chars:
            problems.append(f"content {len(doc.content or '')} chars")
        if doc.date is None or doc.date.tzinfo is None:
            problems.append("date missing or naive")
        checks.expect(
            f"ingested: {label}",
            not problems,
            "; ".join(problems) or f"{len(doc.content or '')} chars",
        )

    checks.expect(
        "every corpus entry ingested",
        found == len(ctx.corpus),
        f"{found}/{len(ctx.corpus)}",
    )

    substack = [e for e in ctx.corpus if e.type == "substack_article"]
    if substack:
        latent = sum(1 for doc in docs if doc.source_type == SourceType.LATENT)
        checks.expect(
            "latent reference stubs",
            latent >= 1,
            f"{latent} LATENT stub(s) from the articles' links",
            warn=True,
        )

    corpus_uris = set(ctx.expected_uris.values())
    extra = [
        doc.source_uri
        for doc in docs
        if doc.source_type not in (SourceType.LATENT, SourceType.CONVERSATION)
        and doc.source_uri not in corpus_uris
    ]
    checks.expect(
        "no unexpected documents",
        not extra,
        f"{len(extra)} non-corpus document(s), e.g. {extra[:2]}",
    )


SPEC = ModuleSpec(name="data", needs=frozenset({Phase.DATA}), check=check)
