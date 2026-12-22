"""``scripts/search_memory.py``: what the operator reads after a text search."""

from __future__ import annotations

from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.types import (
    DocumentMeta,
    MatchedChild,
    RetrievalResult,
    RetrievedParent,
)


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.search_memory as module

    return module


@pytest.fixture
def retrieve(mocker, cli_module) -> AsyncMock:
    """Retrieval, faked; Mongo, the tenant and the embedding model are stubbed."""

    mocker.patch.object(cli_module, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(
        cli_module,
        "resolve_user_id",
        new_callable=AsyncMock,
        return_value=PydanticObjectId(),
    )
    mocker.patch.object(cli_module, "get_embedding_model")
    return mocker.patch.object(
        cli_module,
        "retrieve_parents",
        new_callable=AsyncMock,
        return_value=RetrievalResult(parents=[_parent()]),
    )


def _parent(content: str = "It stores parents without vectors.") -> RetrievedParent:
    return RetrievedParent(
        parent_id="p1",
        chunk_index=0,
        heading_path=["Retrieval", "Parents"],
        content=content,
        score=0.032,
        document=DocumentMeta(document_id="doc1", title="Memory for AI Agents"),
        matched_children=[
            MatchedChild(child_id="c0", chunk_index=0, content="a", score=0.03),
            MatchedChild(child_id="c1", chunk_index=1, content="b", score=0.01),
        ],
    )


def test_each_parent_prints_its_score_title_heading_and_match_count(
    cli_module, retrieve
) -> None:
    result = CliRunner().invoke(cli_module.main, ["--query", "q", "--top-k", "3"])

    assert result.exit_code == 0
    assert retrieve.await_args.kwargs["top_k"] == 3
    assert result.output.splitlines()[0] == (
        "[0.032] Memory for AI Agents — Retrieval > Parents"
    )
    assert "matched children: 2" in result.output


def test_a_long_parent_prints_only_an_excerpt(cli_module, retrieve) -> None:
    retrieve.return_value = RetrievalResult(parents=[_parent("x" * 20_000)])

    result = CliRunner().invoke(cli_module.main, ["--query", "q"])

    assert 0 < result.output.count("x") < 1_000


def test_an_empty_result_exits_zero(cli_module, retrieve) -> None:
    retrieve.return_value = RetrievalResult(outcome="nothing_found")

    result = CliRunner().invoke(cli_module.main, ["--query", "q"])

    assert result.exit_code == 0
    assert result.output.strip() == "No results."


@pytest.mark.parametrize(
    ("search_mode", "parents", "expected"),
    [
        ("text_only", [_parent()], "Memory for AI Agents"),
        ("vector_only", [], "No results."),
    ],
)
def test_a_degraded_search_prints_its_caveat_first(
    cli_module,
    retrieve,
    search_mode: str,
    parents: list[RetrievedParent],
    expected: str,
) -> None:
    retrieve.return_value = RetrievalResult(parents=parents, search_mode=search_mode)

    result = CliRunner().invoke(cli_module.main, ["--query", "q"])

    caveat, *rest = result.output.splitlines()
    assert search_mode in caveat
    assert "may miss matches" in caveat
    assert expected in "\n".join(rest)


def test_both_searches_down_is_one_retryable_line_and_exit_one(
    cli_module, retrieve
) -> None:
    retrieve.side_effect = SearchUnavailableError("both searches are unavailable")

    result = CliRunner().invoke(cli_module.main, ["--query", "q"])

    assert result.exit_code == 1
    (line,) = result.output.splitlines()
    assert "both searches are unavailable" in line
    assert "retryable" in line
