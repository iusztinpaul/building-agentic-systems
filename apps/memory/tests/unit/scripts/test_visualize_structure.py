"""``scripts/visualize_structure.py``: which reader each memory mode draws from."""

from __future__ import annotations

from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

from tree.memory.graph.types import QueryResult
from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.structure import EMPTY_MEMORY_MESSAGE, NO_RESULTS_MESSAGE
from tree.memory.rag.types import (
    DocumentMeta,
    MemoryStructure,
    RetrievalResult,
    RetrievedParent,
)

_READERS = {
    "fetch_rag_structure": MemoryStructure,
    "fetch_retrieval_structure": MemoryStructure,
    "fetch_full_graph": QueryResult,
    "query_memory": QueryResult,
}


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.visualize_structure as module

    return module


@pytest.fixture
def render(mocker, cli_module) -> MagicMock:
    """The renderer, faked; Mongo, the tenant and the embedding model are stubbed."""

    mocker.patch.object(cli_module, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(
        cli_module,
        "resolve_user_id",
        new_callable=AsyncMock,
        return_value=PydanticObjectId(),
    )
    mocker.patch.object(cli_module, "get_embedding_model")
    return mocker.patch.object(
        cli_module, "visualize_query_result", return_value="/tmp/x.html"
    )


@pytest.fixture
def retrieve(mocker, cli_module) -> AsyncMock:
    parent = RetrievedParent(
        parent_id="p1",
        content="parent",
        score=0.03,
        document=DocumentMeta(document_id="doc1"),
    )
    return mocker.patch.object(
        cli_module,
        "retrieve_parents",
        new_callable=AsyncMock,
        return_value=RetrievalResult(parents=[parent]),
    )


@pytest.fixture
def readers(mocker, cli_module, retrieve) -> dict[str, AsyncMock]:
    """The four structure readers, each returning its own one-node result."""

    return {
        name: mocker.patch.object(
            cli_module,
            name,
            new_callable=AsyncMock,
            return_value=result(nodes=[{"_id": name}], edges=[]),
        )
        for name, result in _READERS.items()
    }


@pytest.mark.parametrize(
    ("mode", "args", "reader", "order"),
    [
        ("rag", [], "fetch_rag_structure", "recency"),
        ("rag", ["--query", "q"], "fetch_retrieval_structure", "relevance"),
        ("graphrag", [], "fetch_full_graph", "recency"),
        ("graphrag", ["--query", "q"], "query_memory", "relevance"),
    ],
    ids=["rag", "rag-query", "graphrag", "graphrag-query"],
)
def test_each_mode_draws_its_own_reader(
    cli_module,
    monkeypatch,
    render,
    readers: dict[str, AsyncMock],
    mode: str,
    args: list[str],
    reader: str,
    order: str,
) -> None:
    monkeypatch.setattr(cli_module.app_config.memory, "mode", mode)

    result = CliRunner().invoke(cli_module.main, [*args, "--max-docs", "7"])

    assert result.exit_code == 0, result.output
    assert [name for name, mock in readers.items() if mock.await_count] == [reader]
    assert render.call_args.args[0] is readers[reader].return_value
    assert render.call_args.kwargs["document_order"] == order
    if not args:
        assert readers[reader].await_args.kwargs["max_docs"] == 7


@pytest.mark.parametrize(
    ("mode", "args", "message"),
    [
        ("rag", [], EMPTY_MEMORY_MESSAGE),
        ("rag", ["--query", "q"], NO_RESULTS_MESSAGE.format(query="q")),
        ("graphrag", [], EMPTY_MEMORY_MESSAGE),
        ("graphrag", ["--query", "q"], NO_RESULTS_MESSAGE.format(query="q")),
    ],
    ids=["rag", "rag-query", "graphrag", "graphrag-query"],
)
def test_nothing_to_draw_prints_why_and_exits_one(
    cli_module,
    monkeypatch,
    render,
    retrieve,
    readers: dict[str, AsyncMock],
    mode: str,
    args: list[str],
    message: str,
) -> None:
    monkeypatch.setattr(cli_module.app_config.memory, "mode", mode)
    retrieve.return_value = RetrievalResult(outcome="nothing_found")
    for name, result in _READERS.items():
        readers[name].return_value = result()

    outcome = CliRunner().invoke(cli_module.main, args)

    assert outcome.exit_code == 1
    assert outcome.output.strip() == message
    render.assert_not_called()


@pytest.mark.parametrize("mode", ["rag", "graphrag"])
def test_both_searches_down_is_one_retryable_line_and_exit_one(
    cli_module,
    monkeypatch,
    render,
    retrieve,
    readers: dict[str, AsyncMock],
    mode: str,
) -> None:
    monkeypatch.setattr(cli_module.app_config.memory, "mode", mode)
    down = SearchUnavailableError("both searches are unavailable")
    retrieve.side_effect = down
    readers["query_memory"].side_effect = down

    result = CliRunner().invoke(cli_module.main, ["--query", "q"])

    assert result.exit_code == 1
    (line,) = result.output.splitlines()
    assert "both searches are unavailable" in line
    assert "retryable" in line
    render.assert_not_called()
