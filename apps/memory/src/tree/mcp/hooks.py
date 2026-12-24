"""**Session-end hook** logic that stores a finished Claude Code session over MCP.

This module imports only the standard library, ``fastmcp`` and ``pydantic``,
because the harness reaches the memory only through MCP.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from fastmcp import Client
from pydantic import BaseModel

logger = logging.getLogger(__name__)

INGEST_TOOL = "ingest_conversation"

_CALL_TIMEOUT_SECONDS = 30.0


class HookInput(BaseModel):
    """The fields of Claude Code's ``SessionEnd`` input that the hook uses.

    Every field is optional, so partial input ends in a logged skip and not in an
    error. The input is specified at
    https://docs.claude.com/en/docs/claude-code/hooks.
    """

    session_id: str = ""
    transcript_path: str = ""
    cwd: str = ""


class TranscriptTurn(BaseModel):
    role: str
    text: str
    timestamp: datetime


def read_hook_input(stream: TextIO) -> HookInput:
    """Parse the ``SessionEnd`` JSON and read bad input as empty fields.

    ``ValueError`` also covers Pydantic's ``ValidationError``.
    """

    try:
        return HookInput.model_validate_json(stream.read().strip() or "{}")
    except (ValueError, OSError) as exc:
        logger.warning("Unreadable SessionEnd input (%s) — read as empty.", exc)
        return HookInput()


def _block_text(content: Any) -> str:
    """Return the text of one ``message.content``, a string or a list of blocks.

    Thinking and tool blocks are dropped, so they never reach memory.
    """

    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    texts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    return "\n".join(texts).strip()


def _parse_timestamp(raw: object, *, naive_warned: bool) -> tuple[datetime, bool]:
    """Parse an ISO-8601 timestamp as UTC and treat a naive one as UTC.

    The returned flag says that the naive warning was logged, so each transcript
    logs it once.
    """

    if not isinstance(raw, str):
        raise ValueError(f"missing timestamp: {raw!r}")
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if not naive_warned:
            logger.warning(
                "Transcript carries naive timestamps (e.g. %s) — assuming UTC.", raw
            )
            naive_warned = True
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC), naive_warned


def parse_transcript(path: Path) -> list[TranscriptTurn]:
    """Read the user and assistant text turns of a transcript.

    Claude Code writes the file asynchronously, so a truncated last line is
    normal. A line that does not parse is skipped with a warning.
    """

    turns: list[TranscriptTurn] = []
    naive_warned = False
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            logger.warning("Skipping malformed transcript line %d: %s", number, exc)
            continue
        if not isinstance(entry, dict) or entry.get("type") not in {
            "user",
            "assistant",
        }:
            continue
        message = entry.get("message")
        text = _block_text(
            message.get("content") if isinstance(message, dict) else None
        )
        if not text:
            continue
        try:
            timestamp, naive_warned = _parse_timestamp(
                entry.get("timestamp"), naive_warned=naive_warned
            )
        except ValueError as exc:
            logger.warning("Skipping transcript line %d: %s", number, exc)
            continue
        turns.append(TranscriptTurn(role=entry["type"], text=text, timestamp=timestamp))
    return turns


def build_ingest_args(turns: list[TranscriptTurn], session_id: str) -> dict[str, Any]:
    """Build the ``ingest_conversation`` arguments for a non-empty ``turns``.

    Memory keeps one version per ``session_uri``. A session that is resumed and
    ended again replaces its stored version, unless the text is identical, which
    answers ``duplicate: true``.
    """

    first = turns[0]
    return {
        "conversation_text": "\n\n".join(
            f"{turn.role.capitalize()}: {turn.text}" for turn in turns
        ),
        "title": (f"Claude Code session {session_id[:8]} — {first.timestamp.date()}"),
        "session_uri": f"claude-session://{session_id}",
        "session_started_at": first.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def load_server_config(
    mcp_json: Path, server_name: str, *, cwd: Path
) -> dict[str, Any]:
    """Return an MCP config that holds one server from ``.mcp.json``.

    FastMCP prefixes the tool names when a config holds several servers. A stdio
    entry gets ``cwd`` because its ``args`` are relative to the repository root.
    It also skips the index bootstrap, which would use up the session-end budget.

    A remote entry passes through unchanged. A server that needs OAuth answers 401
    and the hook logs a skip. ``auth: "oauth"`` would not help, because FastMCP
    keeps tokens in memory and every session end would open a browser.
    """

    servers = json.loads(mcp_json.read_text(encoding="utf-8")).get("mcpServers", {})
    if server_name not in servers:
        raise KeyError(
            f"No MCP server {server_name!r} in {mcp_json}; "
            f"known servers: {sorted(servers)}"
        )
    entry = dict(servers[server_name])
    if "command" in entry:
        entry["cwd"] = str(cwd)
        entry["env"] = {**entry.get("env", {}), "MCP_SKIP_INDEX_BOOTSTRAP": "1"}
    return {"mcpServers": {server_name: entry}}


def _answer_text(result: Any) -> str:
    """Return the first text block of a ``CallToolResult``.

    The other block types, such as images, have no ``text`` attribute.
    """

    for block in result.content:
        text = getattr(block, "text", None)
        if isinstance(text, str) and text:
            return text
    return ""


async def run(
    hook_input: HookInput, mcp_json: Path, server_name: str, *, min_words: int = 200
) -> int:
    """Ingest the finished session and always return 0.

    A memory failure must never block the end of a session, so every problem logs
    one line and returns. A transcript below ``min_words`` is skipped as noise.

    Claude Code kills the hook after 60 seconds. The tool call times out after 30
    seconds, which leaves time for the server to start and for the log line.

    A relative ``transcript_path`` belongs to the working directory of the process
    and not to ``hook_input.cwd``.
    """

    if not hook_input.session_id or not hook_input.transcript_path:
        logger.info("SessionEnd input has no session_id / transcript_path — skipped.")
        return 0

    transcript = Path(hook_input.transcript_path).expanduser()
    if not transcript.is_file():
        logger.info("Transcript %s does not exist — skipped.", transcript)
        return 0

    try:
        turns = parse_transcript(transcript)
    except OSError as exc:
        logger.warning("Unreadable transcript %s (%s) — skipped.", transcript, exc)
        return 0

    words = sum(len(turn.text.split()) for turn in turns)
    if words < min_words:
        logger.info("Transcript %d words < %d — skipped.", words, min_words)
        return 0

    try:
        config = load_server_config(
            mcp_json, server_name, cwd=mcp_json.parent.resolve()
        )
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        logger.warning("Cannot read MCP server config (%s) — skipped.", exc)
        return 0

    arguments = build_ingest_args(turns, hook_input.session_id)
    try:
        async with Client(config) as client:
            result = await client.call_tool(
                INGEST_TOOL,
                arguments,
                raise_on_error=False,
                timeout=_CALL_TIMEOUT_SECONDS,
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "%s unreachable on %r (%s: %s) — session not persisted.",
            INGEST_TOOL,
            server_name,
            type(exc).__name__,
            exc,
        )
        return 0

    answer = _answer_text(result)
    try:
        receipt = json.loads(answer)
    except json.JSONDecodeError:
        receipt = None

    if result.is_error or not isinstance(receipt, dict):
        logger.warning("%s answered %s — session not persisted.", INGEST_TOOL, answer)
        return 0

    if "error_type" in receipt:
        logger.warning(
            "%s answered error_type=%s retryable=%s: %s — session not persisted.",
            INGEST_TOOL,
            receipt.get("error_type"),
            receipt.get("retryable"),
            receipt.get("message"),
        )
        return 0

    logger.info(
        "Ingested session %s duplicate=%s flow_run_id=%s status=%s",
        receipt.get("source_uri"),
        receipt.get("duplicate"),
        receipt.get("flow_run_id"),
        receipt.get("status"),
    )
    return 0
