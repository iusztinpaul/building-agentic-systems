"""``scripts/visualize_embeddings.py``: when it draws, when it refuses, what it warns."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

from tree.memory.clustering.types import (
    EmbeddingMap,
    MapPoint,
    MemoryClusterInfo,
    QueryMap,
)
from tree.memory.rag.structure import NO_RESULTS_MESSAGE
from tree.memory.rag.types import (
    DocumentMeta,
    MatchedChild,
    RetrievalResult,
    RetrievedParent,
)
from tree.memory.visualize.embeddings import NO_EMBEDDINGS_MESSAGE, missing_2d_warning


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.visualize_embeddings as module

    return module


@pytest.fixture
def browser(mocker, cli_module) -> MagicMock:
    return mocker.patch.object(cli_module.webbrowser, "open", return_value=True)


@pytest.fixture
def render(mocker, cli_module, browser, tmp_path: Path) -> MagicMock:
    """The file writer, faked; Mongo and the tenant are stubbed."""

    mocker.patch.object(cli_module, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(
        cli_module,
        "resolve_user_id",
        new_callable=AsyncMock,
        return_value=PydanticObjectId(),
    )
    return mocker.patch.object(
        cli_module, "render_embedding_map_file", return_value=tmp_path / "map.html"
    )


@pytest.fixture
def load_map(mocker, cli_module) -> AsyncMock:
    return mocker.patch.object(
        cli_module,
        "load_embedding_map",
        new_callable=AsyncMock,
        return_value=_embedding_map(),
    )


def _point(chunk_id: str) -> MapPoint:
    return MapPoint(
        chunk_id=chunk_id,
        x=0.0,
        y=0.0,
        cluster_id=0,
        title=None,
        heading_path=[],
        snippet="",
    )


def _embedding_map(*, drawn: int = 12, unclustered: int = 0) -> EmbeddingMap:
    cluster = MemoryClusterInfo(
        cluster_id=0, label="Cluster 1", size=12, centroid_x=0.0, centroid_y=0.0
    )
    return EmbeddingMap(
        run_id="run-1" if drawn else None,
        clusters=[cluster] if drawn else [],
        points=[_point(f"chunk-{index}") for index in range(drawn)],
        total_children=drawn + unclustered,
        unclustered=unclustered,
        clustered=drawn,
        noise=0,
        plotted_documents=3,
        total_documents=3,
    )


@pytest.mark.parametrize(
    ("embedding_map", "message"),
    [
        (None, NO_EMBEDDINGS_MESSAGE),
        (_embedding_map(drawn=0, unclustered=4), missing_2d_warning(4, 4)),
    ],
    ids=["nothing-embedded", "never-clustered"],
)
def test_nothing_to_draw_prints_why_and_writes_no_file(
    cli_module, render, load_map, embedding_map: EmbeddingMap | None, message: str
) -> None:
    load_map.return_value = embedding_map

    result = CliRunner().invoke(cli_module.main, ["--no-open"])

    assert result.exit_code == 1
    assert result.output.strip() == message
    render.assert_not_called()


def test_a_fresh_map_is_drawn_uncapped_and_its_path_printed(
    cli_module, render, load_map, browser
) -> None:
    result = CliRunner().invoke(
        cli_module.main, ["--hulls", "--output", "/tmp/map.html", "--no-open"]
    )

    assert result.exit_code == 0, result.output
    assert load_map.await_args.kwargs["capped"] is False
    payload, output = render.call_args.args
    assert payload["hulls"] is True
    assert output == "/tmp/map.html"
    assert result.output.splitlines()[0] == f"Wrote {render.return_value}"
    browser.assert_not_called()


def test_a_stale_map_warns_before_anything_else(cli_module, render, load_map) -> None:
    load_map.return_value = _embedding_map(drawn=9, unclustered=3)

    result = CliRunner().invoke(cli_module.main, ["--no-open"])

    assert result.exit_code == 0
    assert result.output.splitlines()[0] == missing_2d_warning(3, 12)


def test_it_opens_the_browser_by_default(cli_module, render, load_map, browser) -> None:
    CliRunner().invoke(cli_module.main, [])

    browser.assert_called_once_with(render.return_value.as_uri())


class TestQueryView:
    @pytest.fixture
    def retrieve(self, mocker, cli_module) -> AsyncMock:
        mocker.patch.object(cli_module, "get_embedding_model")
        hit = RetrievedParent(
            parent_id="p1",
            content="Body.",
            score=0.03,
            document=DocumentMeta(document_id="doc-1"),
            matched_children=[MatchedChild(child_id="c1", content="Hit.", score=0.03)],
        )
        return mocker.patch.object(
            cli_module,
            "retrieve_parents",
            new_callable=AsyncMock,
            return_value=RetrievalResult(parents=[hit]),
        )

    def test_it_draws_the_matched_children_over_the_uncapped_cloud(
        self, mocker, cli_module, render, retrieve
    ) -> None:
        load = mocker.patch.object(
            cli_module,
            "load_query_map",
            new_callable=AsyncMock,
            return_value=QueryMap(
                matched=[_point("c1")],
                reference=[_point("other")],
                matched_without_2d=0,
                plotted_documents=1,
                total_documents=1,
            ),
        )

        result = CliRunner().invoke(
            cli_module.main, ["--query", "rag", "--top-k", "3", "--no-open"]
        )

        assert result.exit_code == 0, result.output
        assert retrieve.await_args.kwargs["top_k"] == 3
        assert load.await_args.args[-1] == {"c1"}
        assert load.await_args.kwargs["capped"] is False
        render.assert_called_once()

    def test_a_query_that_matches_nothing_exits_one_without_a_file(
        self, cli_module, render, retrieve
    ) -> None:
        retrieve.return_value = RetrievalResult(outcome="nothing_found")

        result = CliRunner().invoke(cli_module.main, ["--query", "tea", "--no-open"])

        assert result.exit_code == 1
        assert result.output.strip() == NO_RESULTS_MESSAGE.format(query="tea")
        render.assert_not_called()
