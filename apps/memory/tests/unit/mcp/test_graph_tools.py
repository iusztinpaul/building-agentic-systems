"""The graphrag-only MCP tools: what each answers to the model, and the graph it
draws beside the answer."""

import gzip
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId, json_util
from fastmcp.tools import ToolResult
from pymongo.errors import PyMongoError

from tests.unit.memory.conftest import FakeMemoryCollection, chunk_star_rows
from tree.entities.graph_files import GraphFile
from tree.entities.memory import MEMORY_COLLECTION, to_stored_vector
from tree.mcp.graph_tools import (
    _serialize,
    deep_search_memory,
    query_memory,
    search_memory,
    visualize_memory_structure,
)
from tree.memory.graph import retrieval
from tree.memory.graph.retrieval import expand_graph
from tree.memory.graph.types import QueryResult
from tree.memory.rag.search import SearchUnavailableError

_UID = "65f1a2b3c4d5e6f7a8b9c0d1"


@pytest.fixture
def request_user_id() -> str:
    """The patched **Request user** seam resolves to this module's tenant."""

    return _UID


def _node(node_id: str, node_type: str, **extra: Any) -> dict[str, Any]:
    return {
        "_id": f"{_UID}:{node_type}:{node_id}",
        "kind": "node",
        "type": node_type,
        "properties": {"name": node_id},
        **extra,
    }


_ALICE = _node("alice", "person")
_PAPER = _node("paper", "document")
_MENTIONS = {
    "_id": "alice|mentions|paper",
    "kind": "edge",
    "type": "mentions",
    "source_node_id": _ALICE["_id"],
    "target_node_id": _PAPER["_id"],
}
_ROWS = [_ALICE, _PAPER, _MENTIONS]
_ROWS_TEXT = json_util.dumps(_ROWS, indent=2)


def _make_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.transport = "streamable-http"
    ctx.lifespan_context = {
        "client": MagicMock(),
        "database": "test_db",
        "llm": MagicMock(),
        "embedding_model": MagicMock(),
    }
    return ctx


async def _graph_file(result: ToolResult) -> GraphFile:
    """The **Graph file** row the tool's resource link names."""

    link = next(b for b in result.content if b.type == "resource_link")
    row = await GraphFile.find_one(GraphFile.name == link.name)
    assert row is not None, link.name
    return row


async def _drawn(result: ToolResult) -> dict[str, Any]:
    """The payload embedded in the delivered page."""

    html = gzip.decompress((await _graph_file(result)).html_gz).decode("utf-8")
    data = html.split("const DATA = ", 1)[1].split(";\n", 1)[0]
    return json.loads(data.replace("<\\/", "</"))


def _patch_query(mocker, tool: Any, rows: list[dict[str, Any]]) -> AsyncMock:
    """Stub the query engine ``tool`` delegates to."""

    if tool is query_memory:
        return mocker.patch(
            "tree.mcp.graph_tools.execute_nl_query", new=AsyncMock(return_value=rows)
        )
    result = QueryResult(
        nodes=[row for row in rows if row.get("kind") != "edge"],
        edges=[row for row in rows if row.get("kind") == "edge"],
    )
    return mocker.patch(
        "tree.mcp.graph_tools.structured_query_memory",
        new=AsyncMock(return_value=result),
    )


def _patch_full_graph(mocker, **outcome: Any) -> AsyncMock:
    return mocker.patch(
        "tree.mcp.graph_tools.fetch_full_graph", new=AsyncMock(**outcome)
    )


def test_serialized_rows_carry_bson_values_and_no_internal_field() -> None:
    oid = ObjectId("507f1f77bcf86cd799439011")
    row = {"_id": oid, "created_at": datetime(2024, 1, 15, tzinfo=UTC)}
    internal = {"embedding": to_stored_vector([0.1, 0.2]), "doc_rank": 1}

    text = _serialize([{**row, **internal}])

    assert "507f1f77bcf86cd799439011" in text
    assert "2024" in text
    assert text == _serialize([row])


@pytest.mark.parametrize("tool", [query_memory, search_memory])
async def test_a_query_answers_the_serialized_rows(mocker, tool: Any) -> None:
    _patch_query(mocker, tool, _ROWS)

    assert await tool(query="alice", ctx=_make_ctx()) == _ROWS_TEXT


@pytest.mark.parametrize("tool", [query_memory, search_memory])
async def test_visualize_answers_the_rows_and_draws_them_for_the_request_user(
    mocker, tool: Any
) -> None:
    _patch_query(mocker, tool, _ROWS)

    result = await tool(query="alice", ctx=_make_ctx(), visualize=True)

    assert _ROWS_TEXT in result.content[0].text
    assert str((await _graph_file(result)).user_id) == _UID
    payload = await _drawn(result)
    assert {n["id"] for n in payload["nodes"]} == {_ALICE["_id"], _PAPER["_id"]}
    assert len(payload["edges"]) == 1


@pytest.mark.parametrize("tool", [query_memory, search_memory])
async def test_rows_without_a_kind_are_answered_without_a_graph(
    mocker, tool: Any
) -> None:
    """An aggregation or projection dropped the field: nothing can be drawn."""

    _patch_query(mocker, tool, [{"_id": "agg", "count": 7}])

    result = await tool(query="how many", ctx=_make_ctx(), visualize=True)

    assert isinstance(result, str)
    assert '"count": 7' in result
    assert "Visualization skipped" in result


async def _no_closure(
    collection: Any, user_id: Any, nodes: list[dict], edges: list[dict]
) -> tuple[list[dict], list[dict]]:
    return nodes, edges


async def _star_search(
    mocker, max_results: int, *, closure: bool = True, visualize: bool = False
) -> str | ToolResult:
    """``search_memory`` over the real ``expand_graph`` on the star fixture:
    11 rows from the hop, then 4 rows from the ``part_of`` closure."""

    client = {
        "test_db": {MEMORY_COLLECTION: FakeMemoryCollection(chunk_star_rows(_UID))}
    }

    async def _query(**call: Any) -> QueryResult:
        return await expand_graph(
            client, "test_db", ["p1", "c1b"], call["user_id"], max_hops=1
        )

    mocker.patch("tree.mcp.graph_tools.structured_query_memory", new=_query)
    closure_off = patch.object(retrieval, "_attach_part_of_closure", _no_closure)
    with nullcontext() if closure else closure_off:
        return await search_memory(
            query="q", ctx=_make_ctx(), max_results=max_results, visualize=visualize
        )


async def test_closure_rows_never_displace_a_search_result(mocker) -> None:
    truncated = await _star_search(mocker, 8)
    everything = json.loads(await _star_search(mocker, 20))
    without = json.loads(await _star_search(mocker, 20, closure=False))

    assert truncated == await _star_search(mocker, 8, closure=False)
    assert everything[: len(without)] == without
    assert {row["_id"] for row in everything[len(without) :]} == {
        "p3",
        "p2>doc1",
        "c3a>p3",
        "p3>doc1",
    }


async def test_the_closure_marker_reaches_neither_the_text_nor_the_graph(
    mocker,
) -> None:
    result = await _star_search(mocker, 20, visualize=True)

    assert "_closure_added" not in result.content[0].text
    assert "_closure_added" not in json.dumps(await _drawn(result))


@pytest.mark.parametrize("max_results", range(1, 8))
async def test_a_truncated_search_view_is_never_empty_at_its_first_document(
    mocker, max_results: int
) -> None:
    """Truncation cuts the best document's rows, which come last here."""

    ranked = [("b", 2), ("c", 3), ("a", 1)]
    rows = []
    for name, rank in ranked:
        rows += [
            _node(f"{name}-p0", "chunk", doc_rank=rank),
            _node(name, "document", doc_rank=rank),
        ]
    rows.insert(1, _node("b-p1", "chunk", doc_rank=2))
    _patch_query(mocker, search_memory, rows)

    result = await search_memory(
        query="q", ctx=_make_ctx(), max_results=max_results, visualize=True
    )

    assert "doc_rank" not in result.content[0].text
    payload = await _drawn(result)
    documents = payload["controls"].get("documents")
    stars = [n for n in payload["nodes"] if n["type"] == "document"]
    if not stars:
        assert documents is None
        return
    assert documents == {
        "shown": len(stars),
        "total": len(stars),
        "order": "relevance",
    }
    assert [n["docRank"] for n in stars].count(1) == 1


async def test_an_unranked_query_view_has_no_documents_control(mocker) -> None:
    _patch_query(mocker, query_memory, _ROWS)

    result = await query_memory(query="q", ctx=_make_ctx(), visualize=True)

    assert "documents" not in (await _drawn(result))["controls"]


async def test_the_structure_of_a_query_is_ranked_by_relevance(mocker) -> None:
    _patch_query(
        mocker,
        visualize_memory_structure,
        [_node("d1", "document", doc_rank=1), _node("d2", "document", doc_rank=2)],
    )
    full_graph = _patch_full_graph(mocker)

    result = await visualize_memory_structure(_make_ctx(), query="alice")

    full_graph.assert_not_awaited()
    assert str((await _graph_file(result)).user_id) == _UID
    payload = await _drawn(result)
    assert len(payload["nodes"]) == 2
    assert payload["controls"]["documents"]["order"] == "relevance"


async def test_the_structure_without_a_query_is_the_recent_full_graph(mocker) -> None:
    query = _patch_query(mocker, visualize_memory_structure, [])
    full_graph = _patch_full_graph(
        mocker,
        return_value=QueryResult(nodes=[_node("d1", "document", doc_rank=1)], edges=[]),
    )

    result = await visualize_memory_structure(_make_ctx(), max_docs=7)

    query.assert_not_awaited()
    assert full_graph.await_args.kwargs["max_docs"] == 7
    assert (await _drawn(result))["controls"]["documents"]["order"] == "recency"


@pytest.mark.parametrize("max_docs", [0, -3])
async def test_the_structure_refuses_max_docs_below_one_before_any_read(
    mocker, max_docs: int
) -> None:
    full_graph = _patch_full_graph(mocker)

    result = await visualize_memory_structure(_make_ctx(), max_docs=max_docs)

    assert json.loads(result)["error_type"] == "invalid_input"
    full_graph.assert_not_awaited()


@pytest.mark.parametrize(
    "tool,engine",
    [
        (search_memory, "structured_query_memory"),
        (query_memory, "execute_nl_query"),
        (deep_search_memory, "structured_query_memory"),
        (visualize_memory_structure, "structured_query_memory"),
    ],
)
async def test_an_unavailable_search_is_retryable_from_every_reader(
    mocker, tool: Any, engine: str
) -> None:
    mocker.patch(
        f"tree.mcp.graph_tools.{engine}",
        new=AsyncMock(side_effect=SearchUnavailableError("both legs down")),
    )

    answer = json.loads(await tool(ctx=_make_ctx(), query="prefect"))

    assert (answer["error_type"], answer["retryable"]) == ("search_unavailable", True)


async def test_an_unreachable_full_graph_answers_like_an_unavailable_search(
    mocker,
) -> None:
    _patch_full_graph(mocker, side_effect=PyMongoError("connection refused"))

    answer = json.loads(await visualize_memory_structure(_make_ctx()))

    assert (answer["error_type"], answer["retryable"]) == ("search_unavailable", True)
