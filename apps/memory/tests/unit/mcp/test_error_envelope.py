"""The ONE **Tool error envelope** every MCP tool answers with.

The cross-tool table: which failure answers which ``error_type``, and whether
the model may retry the same call.
"""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from prefect.exceptions import ObjectNotFound, PrefectHTTPStatusError
from pymongo.errors import ServerSelectionTimeoutError

from tree.data.web.web_scrape import MAX_URLS_PER_CALL
from tree.data.web.web_serp import BrightDataCooldownError
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.mcp import graph_tools, tools

_URL = "https://example.com/post"
_PAIR = {"source_node_id": "a", "target_node_id": "b", "reviewed_by": "paul"}


def _tool_fn(tool: Any) -> Any:
    """Unwrap FastMCP's ``FunctionTool`` back to the coroutine it registered."""

    return getattr(tool, "fn", tool)


async def _answer(tool: Any, **kwargs: Any) -> tuple[str, bool]:
    """Call ``tool``, assert it answered an envelope, return what a client branches on."""

    ctx = MagicMock()
    ctx.lifespan_context = {
        "client": MagicMock(),
        "database": "test_db",
        "embedding_model": MagicMock(),
        "llm": MagicMock(),
        "thread_id": "mcp-session-test",
    }
    payload = json.loads(await _tool_fn(tool)(ctx=ctx, **kwargs))
    assert set(payload) == {"error_type", "retryable", "message"}, payload
    assert payload["message"]
    return payload["error_type"], payload["retryable"]


def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.com")
    return httpx.HTTPStatusError(
        f"HTTP {status_code}",
        request=request,
        response=httpx.Response(status_code, request=request),
    )


def _prefect_http_error(status_code: int) -> PrefectHTTPStatusError:
    """The error ``PrefectHttpxAsyncClient`` raises for a non-2xx answer."""

    return PrefectHTTPStatusError.from_httpx_error(_http_status_error(status_code))


@pytest.mark.parametrize(
    "tool,kwargs,error_type",
    [
        (tools.ingest_url, {"url": "ftp://example.com/post"}, "unsupported_url"),
        (tools.ingest_conversation, {"conversation_text": "\n\t "}, "invalid_input"),
        (
            tools.scrape_web,
            {"urls": [f"{_URL}/{i}" for i in range(MAX_URLS_PER_CALL + 1)]},
            "invalid_input",
        ),
        (graph_tools.review_list_pending, {"entity_type": "dragon"}, "invalid_input"),
        (tools.search_memory, {"query": "\n\t "}, "invalid_input"),
        (graph_tools.search_memory, {"query": "\n\t "}, "invalid_input"),
        (graph_tools.query_memory, {"query": "\n\t "}, "invalid_input"),
        (graph_tools.deep_search_memory, {"query": "\n\t "}, "invalid_input"),
        (
            graph_tools.visualize_memory_structure,
            {"query": "prefect", "top_k": 0},
            "invalid_input",
        ),
    ],
    ids=[
        "ingest_url:scheme",
        "ingest_conversation:blank",
        "scrape_web:too-many",
        "review_list_pending:entity-type",
        "rag:search_memory:blank",
        "graphrag:search_memory:blank",
        "query_memory:blank",
        "deep_search_memory:blank",
        "graphrag:visualize_memory_structure:top-k",
    ],
)
async def test_bad_input_is_not_retryable(
    tool: Any, kwargs: dict[str, Any], error_type: str
) -> None:
    assert await _answer(tool, **kwargs) == (error_type, False)


@pytest.mark.parametrize(
    "tool,kwargs,target,error_type",
    [
        (
            tools.ingest_file,
            {"file_path": "/tmp/notes.md", "content": "body"},
            "tree.mcp.tools.dispatch_online_pipeline",
            "file_error",
        ),
        (
            graph_tools.review_confirm,
            _PAIR,
            "tree.mcp.graph_tools._review_duplicate",
            "invalid_state",
        ),
        (
            graph_tools.review_reject,
            _PAIR,
            "tree.mcp.graph_tools._review_duplicate",
            "invalid_state",
        ),
    ],
    ids=["ingest_file:oversized", "review_confirm", "review_reject"],
)
async def test_a_rejection_by_the_memory_is_not_retryable(
    mocker, tool: Any, kwargs: dict[str, Any], target: str, error_type: str
) -> None:
    mocker.patch(target, new_callable=AsyncMock, side_effect=ValueError("rejected"))

    assert await _answer(tool, **kwargs) == (error_type, False)


@pytest.mark.parametrize(
    "tool,kwargs,target",
    [
        (tools.ingest_url, {"url": _URL}, "tree.online.Document.find_one"),
        (
            graph_tools.review_list_pending,
            {},
            "tree.mcp.graph_tools._find_pending_duplicates",
        ),
        (
            graph_tools.review_confirm,
            _PAIR,
            "tree.mcp.graph_tools._review_duplicate",
        ),
        (
            graph_tools.review_reject,
            _PAIR,
            "tree.mcp.graph_tools._review_duplicate",
        ),
    ],
    ids=["ingest_url", "review_list_pending", "review_confirm", "review_reject"],
)
async def test_an_unreachable_mongo_is_storage_unavailable(
    mocker, tool: Any, kwargs: dict[str, Any], target: str
) -> None:
    """NOT ``search_unavailable``: none of these calls searched anything."""

    mocker.patch(
        target,
        new_callable=AsyncMock,
        side_effect=ServerSelectionTimeoutError("no servers available"),
    )

    assert await _answer(tool, **kwargs) == ("storage_unavailable", True)


@pytest.mark.parametrize(
    "exc,error_type,retryable",
    [
        (ValueError("query must not be empty"), "invalid_input", False),
        (BrightDataConfigurationError("no zone"), "configuration_error", False),
        (BrightDataRequestError("HTTP 503"), "fetch_failed", True),
        (BrightDataCooldownError("recently failed"), "fetch_failed", True),
        (httpx.ConnectError("refused"), "network_error", True),
        (httpx.ReadTimeout(""), "network_error", True),
        (_http_status_error(429), "http_error", True),
        (_http_status_error(500), "http_error", True),
        (_http_status_error(503), "http_error", True),
        (_http_status_error(400), "http_error", False),
        (_http_status_error(404), "http_error", False),
    ],
    ids=[
        "value-error",
        "configuration",
        "request",
        "cooldown",
        "connect",
        "timeout",
        "429",
        "500",
        "503",
        "400",
        "404",
    ],
)
async def test_search_web_maps_every_serp_failure(
    mocker, exc: Exception, error_type: str, retryable: bool
) -> None:
    mocker.patch("tree.mcp.tools.web_search", new_callable=AsyncMock, side_effect=exc)

    assert await _answer(tools.search_web, query="prefect") == (error_type, retryable)


@pytest.mark.parametrize(
    "exc,error_type,retryable",
    [
        (_prefect_http_error(401), "configuration_error", False),
        (_prefect_http_error(403), "configuration_error", False),
        (_prefect_http_error(404), "configuration_error", False),
        (ObjectNotFound(_http_status_error(404)), "configuration_error", False),
        (_prefect_http_error(422), "internal_error", False),
        (_prefect_http_error(429), "pipeline_unavailable", True),
        (_prefect_http_error(500), "pipeline_unavailable", True),
        (_prefect_http_error(503), "pipeline_unavailable", True),
        (httpx.ConnectError("refused"), "pipeline_unavailable", True),
        (httpx.ReadTimeout("timed out"), "pipeline_unavailable", True),
    ],
    ids=[
        "401",
        "403",
        "404",
        "object-not-found",
        "422",
        "429",
        "500",
        "503",
        "connect-error",
        "read-timeout",
    ],
)
async def test_the_ingest_dispatch_boundary_maps_prefect_failures(
    mocker, exc: Exception, error_type: str, retryable: bool
) -> None:
    """Only Prefect's bad minutes are worth a retry."""

    mocker.patch(
        "tree.mcp.tools.dispatch_online_pipeline",
        new_callable=AsyncMock,
        side_effect=exc,
    )

    assert await _answer(tools.ingest_url, url=_URL) == (error_type, retryable)


_FIRST_AWAIT = {
    "rag:search_memory": (
        tools.search_memory,
        {"query": "prefect"},
        "tree.mcp.tools.retrieve_parents",
    ),
    "rag:visualize_memory_structure": (
        tools.visualize_memory_structure,
        {"query": "prefect"},
        "tree.mcp.tools.retrieve_parents",
    ),
    "visualize_memory_embeddings": (
        tools.visualize_memory_embeddings,
        {},
        "tree.mcp.tools.load_embedding_map",
    ),
    "graphrag:visualize_memory_structure:blank-query": (
        graph_tools.visualize_memory_structure,
        {"query": " \n"},
        "tree.mcp.graph_tools.fetch_full_graph",
    ),
    "ingest_url": (
        tools.ingest_url,
        {"url": _URL},
        "tree.mcp.tools.dispatch_online_pipeline",
    ),
    "ingest_file": (
        tools.ingest_file,
        {"file_path": "/tmp/notes.md", "content": "body"},
        "tree.mcp.tools.dispatch_online_pipeline",
    ),
    "ingest_conversation": (
        tools.ingest_conversation,
        {"conversation_text": "Alice likes Python."},
        "tree.mcp.tools.dispatch_online_pipeline",
    ),
    "search_web": (
        tools.search_web,
        {"query": "prefect"},
        "tree.mcp.tools.web_search",
    ),
    "scrape_web": (tools.scrape_web, {"urls": [_URL]}, "tree.mcp.tools._scrape_one"),
    "graphrag:search_memory": (
        graph_tools.search_memory,
        {"query": "prefect"},
        "tree.mcp.graph_tools.structured_query_memory",
    ),
    "query_memory": (
        graph_tools.query_memory,
        {"query": "prefect"},
        "tree.mcp.graph_tools.execute_nl_query",
    ),
    "deep_search_memory": (
        graph_tools.deep_search_memory,
        {"query": "prefect"},
        "tree.mcp.graph_tools.structured_query_memory",
    ),
    "graphrag:visualize_memory_structure": (
        graph_tools.visualize_memory_structure,
        {"query": "prefect"},
        "tree.mcp.graph_tools.structured_query_memory",
    ),
    "review_list_pending": (
        graph_tools.review_list_pending,
        {},
        "tree.mcp.graph_tools._find_pending_duplicates",
    ),
    "review_confirm": (
        graph_tools.review_confirm,
        _PAIR,
        "tree.mcp.graph_tools._review_duplicate",
    ),
    "review_reject": (
        graph_tools.review_reject,
        _PAIR,
        "tree.mcp.graph_tools._review_duplicate",
    ),
}


@pytest.mark.parametrize("name", sorted(_FIRST_AWAIT))
async def test_no_tool_raises_through_fastmcp(
    mocker, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    """An unpredicted failure is a non-retryable envelope, its traceback logged."""

    tool, kwargs, target = _FIRST_AWAIT[name]
    mocker.patch(
        target, new_callable=AsyncMock, side_effect=RuntimeError("unexpected boom")
    )

    assert await _answer(tool, **kwargs) == ("internal_error", False)
    assert any(record.exc_info for record in caplog.records)
