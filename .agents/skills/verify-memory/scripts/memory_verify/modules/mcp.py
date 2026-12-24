"""``mcp`` — the FastMCP server answers over its real transport (streamable HTTP).

Read-only: the tool NAMES per mode, the identity header (ADR-014), a golden
search, the error envelope (ADR-008) and a graph download link. Mutating: the
duplicate receipt for an already-ingested corpus file, and a conversation ingest
that runs the whole online pipeline to COMPLETED.
"""

import json
from datetime import UTC, datetime
from typing import Any

from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from memory_verify.config import verify_config
from memory_verify.context import VerifyContext
from memory_verify.runs import run_duration_s, wait_for_final
from memory_verify.types import Checks, ModuleSpec, Phase
from tree.config.sources import LocalFileSource, resolve_local_file
from tree.mcp.request_user import ACTOR_EMAIL_HEADER

_CONVERSATION = (
    "User: Let's call the new retry scheme the teal heron protocol.\n\n"
    "Assistant: Noted — the teal heron protocol retries each shard three times "
    "with exponential backoff before marking it failed."
)
"""A short synthetic session; the phrase "teal heron protocol" makes it findable."""


def _client(ctx: VerifyContext, *, with_header: bool = True) -> Client:
    headers = {ACTOR_EMAIL_HEADER: verify_config.user_identifier} if with_header else {}
    return Client(StreamableHttpTransport(ctx.mcp_url or "", headers=headers))


def _text(result: Any) -> str:
    for block in result.content:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text:
            return text
    return ""


def _json(result: Any) -> Any:
    try:
        return json.loads(_text(result))
    except json.JSONDecodeError:
        return None


async def check(ctx: VerifyContext, checks: Checks) -> None:
    cfg = verify_config
    expected = sorted(cfg.mcp_tools.get(ctx.mode, []))
    async with _client(ctx) as client:
        names = sorted(tool.name for tool in await client.list_tools())
        checks.expect(
            f"tool names ({ctx.mode})",
            names == expected,
            f"{len(names)} tools; extra {sorted(set(names) - set(expected))}, "
            f"missing {sorted(set(expected) - set(names))}",
        )

        if cfg.golden_queries:
            answer = _json(
                await client.call_tool(
                    "search_memory", {"query": cfg.golden_queries[0].query}
                )
            )
            if ctx.mode == "rag":
                ok = isinstance(answer, dict) and answer.get("outcome") == "found"
            else:
                ok = isinstance(answer, list) and len(answer) > 0
            checks.expect("search_memory answers", ok, str(answer)[:160])

        blank = _json(await client.call_tool("search_memory", {"query": "  "}))
        checks.expect(
            "error envelope",
            isinstance(blank, dict)
            and blank.get("error_type") == "invalid_input"
            and blank.get("retryable") is False,
            str(blank)[:160],
        )

        structure = await client.call_tool("visualize_memory_structure", {})
        link = next(
            (
                str(getattr(b, "uri", ""))
                for b in structure.content
                if "graphs://" in str(getattr(b, "uri", ""))
            ),
            None,
        )
        if checks.expect(
            "graph download link", link is not None, "a graphs://…html.gz link"
        ):
            contents = await client.read_resource(link)
            checks.expect(
                "graph download resolves", bool(contents), f"{len(contents)} part(s)"
            )

    async with _client(ctx, with_header=False) as anonymous:
        answer = _json(await anonymous.call_tool("search_memory", {"query": "agents"}))
        checks.expect(
            "missing identity header",
            isinstance(answer, dict)
            and answer.get("error_type") == "configuration_error",
            str(answer)[:160],
        )


async def mutate(ctx: VerifyContext, checks: Checks) -> None:
    files = [e for e in ctx.corpus if isinstance(e, LocalFileSource)]
    if not files:
        checks.skip("duplicate receipt (ingest_file)", "no local file in the corpus")
    async with _client(ctx) as client:
        if files:
            path = resolve_local_file(files[0].uri)
            receipt = (
                _json(
                    await client.call_tool(
                        "ingest_file",
                        {
                            "file_path": str(path),
                            "content": path.read_text(encoding="utf-8"),
                        },
                    )
                )
                or {}
            )
            checks.expect(
                "duplicate receipt (ingest_file)",
                receipt.get("duplicate") is True and receipt.get("flow_run_id") is None,
                str(receipt)[:160],
            )

        session_uri = f"verify-session://{ctx.started_at:%Y%m%dT%H%M%SZ}-{ctx.mode}"
        args = {
            "conversation_text": _CONVERSATION,
            "title": "Verify session",
            "session_uri": session_uri,
            "session_started_at": datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        first = _json(await client.call_tool("ingest_conversation", args)) or {}
        dispatched = first.get("duplicate") is False and bool(first.get("flow_run_id"))
        checks.expect("ingest_conversation dispatches", dispatched, str(first)[:160])
        if dispatched:
            state = await wait_for_final(str(first["flow_run_id"]), timeout_s=1800)
            ctx.metrics.online_ingest_s = await run_duration_s(
                str(first["flow_run_id"])
            )
            checks.expect("online pipeline completed", state == "Completed", state)
        second = _json(await client.call_tool("ingest_conversation", args)) or {}
        checks.expect(
            "duplicate receipt (ingest_conversation)",
            second.get("duplicate") is True and second.get("flow_run_id") is None,
            str(second)[:160],
        )


SPEC = ModuleSpec(
    name="mcp",
    needs=frozenset({Phase.DATA, Phase.EXTRACTION, Phase.INDEXING}),
    needs_mcp=True,
    check=check,
    mutate=mutate,
)
