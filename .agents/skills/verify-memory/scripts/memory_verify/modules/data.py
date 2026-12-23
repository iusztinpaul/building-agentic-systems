"""``data`` — the data pipeline wrote the well-formed Documents the corpus asks for.

An article, a video, a page or a file stores one Document under its own URI. A
dataset or a feed stores several under other URIs, so its Documents are the ones
of its source type that no other entry accounts for, and only their number is
pinned.
"""

import re

from memory_verify.config import verify_config
from memory_verify.context import VerifyContext, fan_out_size, stored_source_type
from memory_verify.types import Checks, ModuleSpec, Phase
from tree.entities.documents import Document, SourceType


_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)\s]*\)")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)\s]*\)")
_LONGEST_WORD_CHARS = 60


def readable_chars(text: str) -> int:
    """How many characters of ``text`` a person reads.

    Images go, a link counts as its label, and so does no token longer than a
    word, such as a bare URL or an inline image's data. A login wall is made of
    those, so its raw length says nothing.
    """

    text = _LINK_RE.sub(r"\1", _IMAGE_RE.sub("", text))
    return len(" ".join(w for w in text.split() if len(w) <= _LONGEST_WORD_CHARS))


def _problems(doc: Document, source_type: SourceType) -> list[str]:
    """What is wrong with one stored Document.

    A dataset row holds its text in ``summary``, which the memory pipeline reads
    when ``content`` is empty.
    """

    readable = readable_chars(doc.content or doc.summary or "")
    problems = []
    if doc.source_type != source_type:
        problems.append(f"source_type {doc.source_type}")
    if doc.ingest_error:
        problems.append(f"ingest_error {doc.ingest_error[:120]}")
    if not (doc.title or "").strip():
        problems.append("empty title")
    if readable < verify_config.min_document_chars:
        problems.append(f"content {readable} readable chars")
    if doc.date is None or doc.date.tzinfo is None:
        problems.append("date missing or naive")
    return problems


async def check(ctx: VerifyContext, checks: Checks) -> None:
    docs = await Document.find({"user_id": ctx.user_id}).to_list()
    by_uri = {doc.source_uri: doc for doc in docs}
    expected = 0
    found = 0

    for entry in ctx.corpus:
        if entry.uri not in ctx.expected_uris:
            continue
        expected += 1
        uri = ctx.expected_uris[entry.uri]
        doc = by_uri.get(uri)
        label = f"{entry.type} {entry.uri}"
        if doc is None or doc.source_type == SourceType.LATENT:
            checks.expect(f"ingested: {label}", False, f"no Document for {uri}")
            continue
        found += 1
        problems = _problems(doc, stored_source_type(entry))
        checks.expect(
            f"ingested: {label}",
            not problems,
            "; ".join(problems) or f"{len(doc.content or '')} chars",
        )

    corpus_uris = set(ctx.expected_uris.values())
    others = [
        doc
        for doc in docs
        if doc.source_type not in (SourceType.LATENT, SourceType.CONVERSATION)
        and doc.source_uri not in corpus_uris
    ]

    for source_type, entries in ctx.fan_out.items():
        label = ", ".join(f"{entry.type} {entry.uri}" for entry in entries)
        sizes = [fan_out_size(entry) for entry in entries]
        stored = [doc for doc in others if doc.source_type == source_type]
        if None in sizes:
            checks.expect(
                f"ingested: {label}",
                False,
                "a feed without max_items stores a different number on each run",
            )
            continue
        wanted = sum(size for size in sizes if size is not None)
        expected += wanted
        found += min(len(stored), wanted)
        problems = [
            f"{doc.source_uri}: {'; '.join(found_problems)}"
            for doc in stored
            if (found_problems := _problems(doc, source_type))
        ]
        if len(stored) != wanted:
            problems.insert(0, f"{len(stored)} document(s), want {wanted}")
        checks.expect(
            f"ingested: {label}",
            not problems,
            " | ".join(problems)
            or f"{wanted} document(s), e.g. {stored[0].source_uri}",
        )

    checks.expect(
        "every corpus entry ingested",
        found == expected,
        f"{found}/{expected} document(s)",
    )

    if any(entry.type == "substack_article" for entry in ctx.corpus):
        latent = sum(1 for doc in docs if doc.source_type == SourceType.LATENT)
        checks.expect(
            "latent reference stubs",
            latent >= 1,
            f"{latent} LATENT stub(s) from the articles' links",
            warn=True,
        )

    extra = [doc.source_uri for doc in others if doc.source_type not in ctx.fan_out]
    checks.expect(
        "no unexpected documents",
        not extra,
        f"{len(extra)} non-corpus document(s), e.g. {extra[:2]}",
    )


SPEC = ModuleSpec(name="data", needs=frozenset({Phase.DATA}), check=check)
