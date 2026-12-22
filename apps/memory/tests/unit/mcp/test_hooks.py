"""The **Session-end hook**: one transcript becomes one ``ingest_conversation``
call, and whatever goes wrong, leaving a session never fails."""

import io
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import pytest

from tree.mcp import hooks
from tree.mcp.hooks import (
    HookInput,
    build_ingest_args,
    load_server_config,
    parse_transcript,
    read_hook_input,
    run,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "session_end_transcript.jsonl"
_SESSION_ID = "3f9a1c2b-7d4e-4a1b-9c8d-0e1f2a3b4c5d"
_REMOTE_ENTRY = {"type": "http", "url": "https://tree-memory.fastmcp.app/mcp"}


class _FakeClient:
    """Stands in for ``fastmcp.Client``: records the call, answers ``answer``."""

    def __init__(self, answer: str = "{}") -> None:
        self._answer = answer
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, config: dict[str, Any]) -> Self:
        return self

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def call_tool(
        self, name: str, arguments: dict[str, Any], **kwargs: Any
    ) -> Any:
        self.calls.append((name, arguments))
        block = type("TextBlock", (), {"type": "text", "text": self._answer})()
        return type("Result", (), {"content": [block], "is_error": False})()


@pytest.fixture
def mcp_json(tmp_path: Path) -> Path:
    """An ``.mcp.json`` with one remote and one stdio server."""

    path = tmp_path / ".mcp.json"
    servers = {
        "remote": _REMOTE_ENTRY,
        "local": {
            "command": "uv",
            "args": ["run", "python", "s.py"],
            "env": {"ENV_FILE_PATH": "../../.env"},
        },
    }
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


@pytest.fixture
def hook_input() -> HookInput:
    return HookInput(session_id=_SESSION_ID, transcript_path=str(_FIXTURE))


def _entry(
    content: str | list[dict[str, str]],
    *,
    role: str = "user",
    timestamp: str = "2026-09-12T08:00:00.000Z",
) -> str:
    return json.dumps(
        {
            "type": role,
            "timestamp": timestamp,
            "message": {"role": role, "content": content},
        }
    )


@pytest.fixture
def transcript(tmp_path: Path) -> Any:
    """Write transcript lines to a file and return its path."""

    def _write(*lines: str) -> Path:
        path = tmp_path / "transcript.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    return _write


def test_importing_the_hook_never_loads_the_server_stack() -> None:
    """The hook runs at every session end: it must stay a light MCP client."""

    probe = (
        "import tree.mcp.hooks, sys, json;"
        "print(json.dumps([m for m in "
        "('tree.mcp.server','tree.mcp.tools','pymongo','prefect','beanie')"
        " if m in sys.modules]))"
    )

    completed = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )

    assert json.loads(completed.stdout.strip().splitlines()[-1]) == []


def test_reads_the_session_end_payload_and_ignores_unknown_keys() -> None:
    payload = {"session_id": "s1", "transcript_path": "/t.jsonl", "reason": "other"}

    hook_input = read_hook_input(io.StringIO(json.dumps(payload)))

    assert (hook_input.session_id, hook_input.transcript_path) == ("s1", "/t.jsonl")


@pytest.mark.parametrize("stdin", ["", "not json at all"])
def test_unreadable_stdin_reads_as_empty_input(stdin: str) -> None:
    assert read_hook_input(io.StringIO(stdin)) == HookInput()


def test_a_transcript_keeps_only_its_text_blocks() -> None:
    turns = parse_transcript(_FIXTURE)

    assert [turn.role for turn in turns] == ["user", "assistant", "assistant", "user"]
    assert turns[0].timestamp == datetime(2026, 9, 12, 8, 2, 11, 123000, tzinfo=UTC)
    assert not [turn for turn in turns if "SECRET_" in turn.text]


def test_a_malformed_line_is_skipped(transcript: Any) -> None:
    path = transcript(
        _entry("first"),
        '{"type": "user", "message": {"role": "us',
        _entry("second", role="assistant"),
    )

    assert [turn.text for turn in parse_transcript(path)] == ["first", "second"]


def test_a_naive_timestamp_is_read_as_utc(transcript: Any) -> None:
    path = transcript(_entry("naive", timestamp="2026-09-12T08:00:00"))

    (turn,) = parse_transcript(path)

    assert turn.timestamp == datetime(2026, 9, 12, 8, 0, tzinfo=UTC)


def test_a_turn_without_text_is_dropped(transcript: Any) -> None:
    path = transcript(_entry([{"type": "tool_result", "content": "out"}]))

    assert parse_transcript(path) == []


def test_the_ingest_arguments_describe_the_session(transcript: Any) -> None:
    path = transcript(_entry("Hello."), _entry("Hi.", role="assistant"))

    assert build_ingest_args(parse_transcript(path), _SESSION_ID) == {
        "conversation_text": "User: Hello.\n\nAssistant: Hi.",
        "title": "Claude Code session 3f9a1c2b — 2026-09-12",
        "session_uri": f"claude-session://{_SESSION_ID}",
        "session_started_at": "2026-09-12T08:00:00Z",
    }


def test_a_stdio_server_is_pinned_to_the_repo_and_skips_the_index_bootstrap(
    mcp_json: Path,
) -> None:
    config = load_server_config(mcp_json, "local", cwd=mcp_json.parent)

    assert list(config["mcpServers"]) == ["local"]
    entry = config["mcpServers"]["local"]
    assert entry["cwd"] == str(mcp_json.parent)
    assert entry["env"] == {
        "ENV_FILE_PATH": "../../.env",
        "MCP_SKIP_INDEX_BOOTSTRAP": "1",
    }


def test_a_remote_server_passes_through_untouched(mcp_json: Path) -> None:
    """Adding ``auth`` would open a browser at every session end."""

    config = load_server_config(mcp_json, "remote", cwd=mcp_json.parent)

    assert config == {"mcpServers": {"remote": _REMOTE_ENTRY}}


async def test_run_ingests_the_session_and_logs_the_receipt(
    mcp_json: Path, hook_input: HookInput, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    fake = _FakeClient(json.dumps({"duplicate": False, "flow_run_id": "run-123"}))
    mocker.patch("tree.mcp.hooks.Client", fake)

    with caplog.at_level(logging.INFO, logger=hooks.__name__):
        assert await run(hook_input, mcp_json, "local") == 0

    ((tool, arguments),) = fake.calls
    assert tool == "ingest_conversation"
    assert arguments["session_uri"] == f"claude-session://{_SESSION_ID}"
    assert "run-123" in caplog.text


@pytest.mark.parametrize(
    "transcript_path,server",
    [
        ("", "local"),
        ("/nonexistent/gone.jsonl", "local"),
        ("short", "local"),
        (str(_FIXTURE), "typo"),
    ],
    ids=["empty-stdin", "missing-transcript", "short-transcript", "unknown-server"],
)
async def test_run_skips_without_calling_the_server(
    mcp_json: Path, transcript: Any, mocker, transcript_path: str, server: str
) -> None:
    fake = _FakeClient()
    mocker.patch("tree.mcp.hooks.Client", fake)
    if transcript_path == "short":
        transcript_path = str(transcript(_entry("two lines only")))
    session_id = _SESSION_ID if transcript_path else ""
    hook_input = HookInput(session_id=session_id, transcript_path=transcript_path)

    assert await run(hook_input, mcp_json, server) == 0
    assert fake.calls == []


async def test_an_unreachable_server_exits_zero_and_is_logged(
    mcp_json: Path, hook_input: HookInput, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch("tree.mcp.hooks.Client", side_effect=ConnectionError("server died"))

    assert await run(hook_input, mcp_json, "local") == 0

    assert "server died" in caplog.text


async def test_an_error_envelope_exits_zero_and_is_logged_as_not_persisted(
    mcp_json: Path, hook_input: HookInput, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    envelope = {
        "error_type": "pipeline_unavailable",
        "retryable": True,
        "message": "Prefect API unreachable",
    }
    mocker.patch("tree.mcp.hooks.Client", _FakeClient(json.dumps(envelope)))

    with caplog.at_level(logging.INFO, logger=hooks.__name__):
        assert await run(hook_input, mcp_json, "local") == 0

    assert "pipeline_unavailable" in caplog.text
    assert "Ingested session" not in caplog.text
