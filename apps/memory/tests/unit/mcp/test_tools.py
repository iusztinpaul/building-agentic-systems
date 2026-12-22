"""The MCP tools both **Memory modes** share, and the rag forms of
``search_memory`` and ``visualize_memory_structure``."""

import gzip
import json
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from beanie import PydanticObjectId
from fastmcp.tools import ToolResult
from prefect.exceptions import PrefectHTTPStatusError
from pymongo.errors import PyMongoError

from tree.config.app_config import app_config
from tree.data.online_pipeline import ConversationSource, FileSource, UrlSource
from tree.entities.graph_files import GraphFile
from tree.mcp.tools import (
    ingest_conversation,
    ingest_file,
    ingest_url,
    scrape_web,
    search_memory,
    visualize_memory_embeddings,
    visualize_memory_structure,
)
from tree.memory.clustering.types import (
    EmbeddingMap,
    MapPoint,
    MemoryClusterInfo,
    QueryMap,
)
from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.structure import (
    EMPTY_MEMORY_MESSAGE,
    NO_RESULTS_MESSAGE,
    synthesize_part_of_edges,
)
from tree.memory.rag.types import (
    DocumentMeta,
    MatchedChild,
    MemoryStructure,
    RetrievalResult,
    RetrievedParent,
)
from tree.memory.visualize.embeddings import NO_EMBEDDINGS_MESSAGE, missing_2d_warning
from tree.models.exceptions import ExtractionError, ModelError
from tree.online import IngestReceipt

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def request_user_id() -> PydanticObjectId:
    """The patched **Request user** seam resolves to this module's tenant."""

    return _USER_ID


@pytest.fixture
def retrieve(mocker) -> AsyncMock:
    """The rag search, answering two parents with one matched child each."""

    return mocker.patch(
        "tree.mcp.tools.retrieve_parents",
        new=AsyncMock(
            return_value=RetrievalResult(parents=[_parent("p1"), _parent("p2")])
        ),
    )


def _make_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.transport = "streamable-http"
    ctx.lifespan_context = {
        "client": MagicMock(),
        "database": "test_db",
        "embedding_model": MagicMock(),
        "thread_id": "mcp-session-test",
    }
    return ctx


def _parent(parent_id: str) -> RetrievedParent:
    return RetrievedParent(
        parent_id=parent_id,
        content=f"Body of {parent_id}.",
        score=0.03,
        document=DocumentMeta(document_id="doc1", title="Memory"),
        matched_children=[
            MatchedChild(child_id=f"{parent_id}#c0", content="A passage.", score=0.03)
        ],
    )


async def _drawn(result: ToolResult) -> dict[str, Any]:
    """The payload in the **Graph file** a tool linked, read as its owner."""

    row = await GraphFile.find_one(
        GraphFile.name == result.content[1].name, GraphFile.user_id == _USER_ID
    )
    assert row is not None
    html = gzip.decompress(row.html_gz).decode("utf-8")
    data = html.split("const DATA = ", 1)[1].split(";\n", 1)[0]
    return json.loads(data.replace("<\\/", "</"))


async def test_scrape_web_answers_every_url_even_when_one_fails(mocker) -> None:
    answers = {
        "https://a.example": {"url": "https://a.example", "success": True},
        "https://b.example": {"url": "https://b.example", "success": False},
        "https://c.example": {"url": "https://c.example", "success": True},
    }
    mocker.patch(
        "tree.mcp.tools._scrape_one",
        AsyncMock(side_effect=lambda url, **_: answers[url]),
    )

    answer = json.loads(await scrape_web(urls=list(answers), ctx=_make_ctx()))

    assert answer == {
        "requested": 3,
        "succeeded": 2,
        "failed": 1,
        "results": list(answers.values()),
    }


async def test_search_memory_answers_the_retrieved_parents(retrieve: AsyncMock) -> None:
    answer = json.loads(await search_memory(query="q", ctx=_make_ctx(), top_k=3))

    assert retrieve.await_args.kwargs["top_k"] == 3
    assert [parent["parent_id"] for parent in answer["parents"]] == ["p1", "p2"]
    assert answer["parents"][0]["content"] == "Body of p1."
    assert answer["parents"][0]["document"]["title"] == "Memory"


async def test_search_memory_says_that_nothing_was_found(retrieve: AsyncMock) -> None:
    """The model reads the word: an off-topic query is not a dead index."""

    retrieve.return_value = RetrievalResult(outcome="nothing_found")

    answer = json.loads(await search_memory(query="q", ctx=_make_ctx()))

    assert (answer["parents"], answer["outcome"]) == ([], "nothing_found")


@pytest.mark.parametrize(
    "exc",
    [
        SearchUnavailableError("both legs down"),
        PyMongoError("connection refused"),
        ExtractionError("Voyage embedding call failed"),
        ModelError("Failed to resolve Modal web URL"),
    ],
    ids=lambda exc: type(exc).__name__,
)
async def test_an_unavailable_search_is_retryable_and_logs_its_traceback(
    retrieve: AsyncMock, caplog: pytest.LogCaptureFixture, exc: Exception
) -> None:
    retrieve.side_effect = exc

    with caplog.at_level(logging.ERROR, logger="tree.mcp.tools"):
        answer = json.loads(await search_memory(query="prefect", ctx=_make_ctx()))

    assert (answer["error_type"], answer["retryable"]) == ("search_unavailable", True)
    assert any(record.exc_info for record in caplog.records)


async def test_a_prefect_failure_never_leaks_the_request_url(mocker) -> None:
    """The error text embeds the Prefect Cloud account and workspace ids."""

    request = httpx.Request("POST", "https://api.prefect.cloud/api/accounts/secret-id")
    error = httpx.HTTPStatusError(
        "HTTP 422", request=request, response=httpx.Response(422, request=request)
    )
    mocker.patch(
        "tree.mcp.tools.dispatch_online_pipeline",
        new=AsyncMock(side_effect=PrefectHTTPStatusError.from_httpx_error(error)),
    )

    result = await ingest_url("https://example.com/post", _make_ctx())

    assert "HTTP 422" in result
    assert "secret-id" not in result


@pytest.mark.parametrize(
    "tool,args,source,echo",
    [
        (
            ingest_url,
            ("https://example.com",),
            UrlSource(uri="https://example.com"),
            {"url": "https://example.com"},
        ),
        (
            ingest_file,
            ("/tmp/notes.md", "body"),
            FileSource(path="/tmp/notes.md", content="body"),
            {"file_path": "/tmp/notes.md"},
        ),
        (
            ingest_conversation,
            ("Alice likes Python.",),
            ConversationSource(text="Alice likes Python."),
            {},
        ),
    ],
    ids=["ingest_url", "ingest_file", "ingest_conversation"],
)
async def test_an_ingest_tool_dispatches_its_source_and_answers_the_receipt(
    mocker, tool: Any, args: tuple[str, ...], source: Any, echo: dict[str, str]
) -> None:
    receipt = IngestReceipt(
        source_uri="https://example.com",
        duplicate=False,
        flow_run_id="run-1",
        status="scheduled",
    )
    dispatch = mocker.patch(
        "tree.mcp.tools.dispatch_online_pipeline", new=AsyncMock(return_value=receipt)
    )

    answer = json.loads(await tool(*args, _make_ctx()))

    assert answer == {**receipt.model_dump(), **echo}
    dispatch.assert_awaited_once_with(source, _USER_ID)


def _point(chunk_id: str, cluster_id: int = 0) -> MapPoint:
    return MapPoint(
        chunk_id=chunk_id,
        x=1.0,
        y=0.5,
        cluster_id=cluster_id,
        title="Memory for AI Agents",
        heading_path=["Memory"],
        snippet="A passage.",
    )


def _embedding_map(*, drawn: int = 3, unclustered: int = 0) -> EmbeddingMap:
    """A one-cluster map with ``drawn`` points and ``unclustered`` chunks missing."""

    return EmbeddingMap(
        run_id="run-1" if drawn else None,
        clusters=[
            MemoryClusterInfo(
                cluster_id=0, label="Cluster 1", size=drawn, centroid_x=0, centroid_y=0
            )
        ]
        if drawn
        else [],
        points=[_point(f"chunk-{index}") for index in range(drawn)],
        total_children=drawn + unclustered,
        unclustered=unclustered,
        clustered=drawn,
        noise=0,
        plotted_documents=1,
        total_documents=1,
    )


class TestEmbeddingMap:
    @pytest.fixture(autouse=True)
    def load_map(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.mcp.tools.load_embedding_map",
            new=AsyncMock(return_value=_embedding_map()),
        )

    @pytest.mark.parametrize(
        "loaded,answer",
        [
            (None, NO_EMBEDDINGS_MESSAGE),
            (_embedding_map(drawn=0, unclustered=3), missing_2d_warning(3, 3)),
        ],
        ids=["no-embedded-chunk", "no-clustering-run"],
    )
    async def test_a_memory_without_a_map_answers_a_sentence(
        self, load_map: AsyncMock, loaded: EmbeddingMap | None, answer: str
    ) -> None:
        load_map.return_value = loaded

        assert await visualize_memory_embeddings(ctx=_make_ctx()) == answer

    @pytest.mark.parametrize("hulls", [True, False])
    async def test_the_map_is_delivered_to_the_request_user(self, hulls: bool) -> None:
        result = await visualize_memory_embeddings(ctx=_make_ctx(), hulls=hulls)

        payload = await _drawn(result)
        assert len(payload["nodes"]) == 3
        assert payload["layout"] == "fixed"
        assert payload["hulls"] is hulls

    async def test_a_stale_map_answers_its_warning_first(
        self, load_map: AsyncMock
    ) -> None:
        load_map.return_value = _embedding_map(unclustered=2)

        result = await visualize_memory_embeddings(ctx=_make_ctx())

        assert result.content[0].text.startswith(missing_2d_warning(2, 5))

    async def test_a_blank_query_draws_the_whole_map(self, retrieve: AsyncMock) -> None:
        result = await visualize_memory_embeddings(ctx=_make_ctx(), query="   ")

        retrieve.assert_not_awaited()
        assert len((await _drawn(result))["nodes"]) == 3


@pytest.mark.usefixtures("retrieve")
class TestEmbeddingMapQuery:
    @pytest.fixture(autouse=True)
    def load_matches(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.mcp.tools.load_query_map",
            new=AsyncMock(return_value=self._matches("p1#c0", "p2#c0")),
        )

    def _matches(self, *chunk_ids: str, without_2d: int = 0) -> QueryMap:
        return QueryMap(
            matched=[_point(chunk_id, cluster_id=-1) for chunk_id in chunk_ids],
            reference=[],
            matched_without_2d=without_2d,
            plotted_documents=1,
            total_documents=1,
        )

    async def test_only_the_matched_children_are_drawn(
        self, retrieve: AsyncMock, load_matches: AsyncMock
    ) -> None:
        result = await visualize_memory_embeddings(
            ctx=_make_ctx(), query="  agent memory ", top_k=4
        )

        assert retrieve.await_args.kwargs["query"] == "agent memory"
        assert retrieve.await_args.kwargs["top_k"] == 4
        assert load_matches.await_args.args[3] == {"p1#c0", "p2#c0"}
        assert load_matches.await_args.kwargs["with_reference"] is False
        nodes = (await _drawn(result))["nodes"]
        assert {node["id"] for node in nodes} == {"p1#c0", "p2#c0"}

    async def test_top_k_is_capped_at_the_document_cap(
        self, retrieve: AsyncMock
    ) -> None:
        cap = app_config.query.full_graph_max_docs

        await visualize_memory_embeddings(ctx=_make_ctx(), query="q", top_k=cap + 1)

        assert retrieve.await_args.kwargs["top_k"] == cap

    async def test_nothing_found_answers_a_sentence(self, retrieve: AsyncMock) -> None:
        retrieve.return_value = RetrievalResult(outcome="nothing_found")

        result = await visualize_memory_embeddings(ctx=_make_ctx(), query="knitting")

        assert result == NO_RESULTS_MESSAGE.format(query="knitting")

    async def test_matches_without_coordinates_answer_only_the_warning(
        self, load_matches: AsyncMock
    ) -> None:
        load_matches.return_value = self._matches(without_2d=1)

        result = await visualize_memory_embeddings(ctx=_make_ctx(), query="q")

        assert result == missing_2d_warning(1, 1)

    async def test_some_matches_without_coordinates_lead_with_the_warning(
        self, load_matches: AsyncMock
    ) -> None:
        load_matches.return_value = self._matches("p1#c0", without_2d=2)

        result = await visualize_memory_embeddings(ctx=_make_ctx(), query="q")

        assert result.content[0].text.startswith(missing_2d_warning(2, 3))

    async def test_an_unavailable_search_is_retryable(
        self, retrieve: AsyncMock
    ) -> None:
        retrieve.side_effect = SearchUnavailableError("both legs down")

        answer = json.loads(
            await visualize_memory_embeddings(ctx=_make_ctx(), query="q")
        )

        assert (answer["error_type"], answer["retryable"]) == (
            "search_unavailable",
            True,
        )

    async def test_top_k_below_one_is_rejected_before_the_search(
        self, retrieve: AsyncMock
    ) -> None:
        answer = json.loads(
            await visualize_memory_embeddings(ctx=_make_ctx(), query="q", top_k=0)
        )

        assert answer["error_type"] == "invalid_input"
        retrieve.assert_not_awaited()


def _tree() -> MemoryStructure:
    """One document, its parent chunk and its child chunk."""

    row = {"kind": "node", "doc_rank": 1}
    nodes = [
        {**row, "_id": "doc1", "type": "document"},
        {
            **row,
            "_id": "p1",
            "type": "chunk",
            "subtype": "parent",
            "parent_id": "doc1",
        },
        {**row, "_id": "c1", "type": "chunk", "subtype": "child", "parent_id": "p1"},
    ]
    return MemoryStructure(nodes=nodes, edges=synthesize_part_of_edges(nodes, _USER_ID))


class TestRagStructure:
    @pytest.fixture(autouse=True)
    def recent_tree(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.mcp.tools.fetch_rag_structure", new=AsyncMock(return_value=_tree())
        )

    @pytest.fixture(autouse=True)
    def retrieved_tree(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.mcp.tools.fetch_retrieval_structure",
            new=AsyncMock(return_value=_tree()),
        )

    @pytest.mark.parametrize("query", ["", "   "])
    async def test_no_query_draws_the_recent_tree(
        self, retrieve: AsyncMock, recent_tree: AsyncMock, query: str
    ) -> None:
        result = await visualize_memory_structure(
            ctx=_make_ctx(), query=query, max_docs=7
        )

        retrieve.assert_not_awaited()
        assert recent_tree.await_args.kwargs == {"max_docs": 7}
        payload = await _drawn(result)
        assert {node["id"] for node in payload["nodes"]} == {"doc1", "p1", "c1"}
        assert len(payload["edges"]) == 2
        assert payload["controls"]["documents"]["order"] == "recency"

    async def test_a_query_draws_the_tree_of_its_matches_by_relevance(
        self, retrieve: AsyncMock, recent_tree: AsyncMock, retrieved_tree: AsyncMock
    ) -> None:
        result = await visualize_memory_structure(
            ctx=_make_ctx(), query="memory", top_k=4
        )

        assert retrieve.await_args.kwargs["query"] == "memory"
        assert retrieve.await_args.kwargs["top_k"] == 4
        assert retrieved_tree.await_args.args[-1] == retrieve.return_value
        recent_tree.assert_not_awaited()
        payload = await _drawn(result)
        assert payload["controls"]["documents"]["order"] == "relevance"

    async def test_nothing_found_answers_a_sentence(self, retrieve: AsyncMock) -> None:
        retrieve.return_value = RetrievalResult(outcome="nothing_found")

        result = await visualize_memory_structure(ctx=_make_ctx(), query="knitting")

        assert result == NO_RESULTS_MESSAGE.format(query="knitting")

    async def test_an_empty_memory_answers_a_sentence(
        self, recent_tree: AsyncMock
    ) -> None:
        recent_tree.return_value = MemoryStructure()

        assert await visualize_memory_structure(ctx=_make_ctx()) == EMPTY_MEMORY_MESSAGE

    @pytest.mark.parametrize("kwargs", [{"max_docs": 0}, {"query": "q", "top_k": 0}])
    async def test_a_limit_below_one_is_rejected_before_any_read(
        self, retrieve: AsyncMock, recent_tree: AsyncMock, kwargs: dict[str, Any]
    ) -> None:
        answer = json.loads(await visualize_memory_structure(ctx=_make_ctx(), **kwargs))

        assert answer["error_type"] == "invalid_input"
        retrieve.assert_not_awaited()
        recent_tree.assert_not_awaited()

    @pytest.mark.parametrize("query", ["q", ""])
    async def test_an_unavailable_store_is_retryable(
        self, retrieve: AsyncMock, recent_tree: AsyncMock, query: str
    ) -> None:
        retrieve.side_effect = SearchUnavailableError("both legs down")
        recent_tree.side_effect = PyMongoError("connection refused")

        answer = json.loads(
            await visualize_memory_structure(ctx=_make_ctx(), query=query)
        )

        assert (answer["error_type"], answer["retryable"]) == (
            "search_unavailable",
            True,
        )
