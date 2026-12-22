"""``scripts/run_data_pipeline.py``: the offline/online split and a data-only dispatch."""

from __future__ import annotations

import logging
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

_OVERRIDES = ["TREE_MODELS__LLM__PROVIDER", "TREE_MODAL__REQUEST_TIMEOUT_S"]


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.run_data_pipeline as module

    return module


@pytest.fixture
def resolve_user(mocker, cli_module) -> AsyncMock:
    return mocker.patch.object(
        cli_module,
        "connect_and_resolve_user",
        new_callable=AsyncMock,
        return_value=PydanticObjectId(),
    )


@pytest.fixture(autouse=True)
def dispatch(mocker, cli_module, resolve_user) -> dict[str, AsyncMock]:
    """Both dispatchers, by mode; nothing reaches Prefect or Mongo."""

    mocker.patch.object(cli_module, "wait_for_dispatch", new_callable=AsyncMock)
    mocker.patch.object(cli_module, "flush_opik")
    return {
        mode: mocker.patch.object(
            cli_module, f"dispatch_{mode}_pipeline", new_callable=AsyncMock
        )
        for mode in ("offline", "online")
    }


@pytest.mark.parametrize(
    "args",
    [
        ["--mode", "online"],
        ["--mode", "online", "--source", "https://x.com/a", "--uri", "https://y.com"],
        ["--mode", "online", "--source", "https://x.com/a", "--source-file", "a.yaml"],
        ["--source", "https://x.com/a"],
        ["--title", "Notes"],
    ],
)
def test_selectors_of_the_wrong_mode_are_a_usage_error(
    cli_module, dispatch, args: list[str]
) -> None:
    result = CliRunner().invoke(cli_module.main, args)

    assert result.exit_code == 2
    dispatch["offline"].assert_not_awaited()
    dispatch["online"].assert_not_awaited()


def test_offline_without_selectors_ingests_the_default_set_with_memory_phases_off(
    cli_module, resolve_user, dispatch
) -> None:
    result = CliRunner().invoke(cli_module.main, ["--user-identifier", "paul"])

    assert result.exit_code == 0, result.output
    resolve_user.assert_awaited_once_with(None, "paul")
    dispatch["offline"].assert_awaited_once_with(
        user_id=resolve_user.return_value,
        source_files=None,
        sources=None,
        run_extraction=False,
        run_indexing=False,
    )


def test_offline_combines_source_files_with_typed_and_untyped_uris(
    cli_module, dispatch
) -> None:
    args = ["--source-file", "sources/backfill.yaml", "--uri", "https://x.com/a"]

    result = CliRunner().invoke(
        cli_module.main, [*args, "--uri", "https://y.com/feed=substack_rss"]
    )

    assert result.exit_code == 0, result.output
    kwargs = dispatch["offline"].await_args.kwargs
    assert kwargs["source_files"] == ["sources/backfill.yaml"]
    assert [(source["uri"], source["type"]) for source in kwargs["sources"]] == [
        ("https://x.com/a", "web"),
        ("https://y.com/feed", "substack_rss"),
    ]


def test_a_huggingface_uri_fails_before_any_dispatch(cli_module, dispatch) -> None:
    result = CliRunner().invoke(
        cli_module.main, ["--uri", "https://x.com/ds=huggingface_dataset"]
    )

    assert result.exit_code != 0
    dispatch["offline"].assert_not_awaited()


def test_online_dispatches_the_file_and_title_without_extraction(
    cli_module, resolve_user, dispatch, tmp_path: Path
) -> None:
    note = tmp_path / "notes.md"
    note.write_text("# Hello", encoding="utf-8")

    result = CliRunner().invoke(
        cli_module.main,
        ["--mode", "online", "--source", str(note), "--title", "My notes"],
    )

    assert result.exit_code == 0, result.output
    source, user_id = dispatch["online"].await_args.args
    assert (source.content, source.title) == ("# Hello", "My notes")
    assert user_id == resolve_user.return_value
    assert dispatch["online"].await_args.kwargs == {"run_extraction": False}


@pytest.mark.parametrize(
    ("mode", "args"),
    [("offline", []), ("online", ["--mode", "online", "--source", "https://x.com/a"])],
    ids=["offline", "online"],
)
def test_an_override_set_in_this_shell_warns_and_still_dispatches(
    cli_module, dispatch, monkeypatch, caplog, mode: str, args: list[str]
) -> None:
    for name in _OVERRIDES:
        monkeypatch.setenv(name, "1")

    with caplog.at_level(logging.WARNING, logger="tree.cli"):
        CliRunner().invoke(cli_module.main, args)

    assert all(name in caplog.text for name in _OVERRIDES)
    dispatch[mode].assert_awaited_once()
