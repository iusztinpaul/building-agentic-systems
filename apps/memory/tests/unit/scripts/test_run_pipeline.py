"""``scripts/run_pipeline.py``: the offline/online split and an end-to-end dispatch."""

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
    import scripts.run_pipeline as module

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
        ["--source", "https://x.com/a"],
    ],
)
def test_selectors_of_the_wrong_mode_are_a_usage_error(
    cli_module, dispatch, args: list[str]
) -> None:
    result = CliRunner().invoke(cli_module.main, args)

    assert result.exit_code == 2
    dispatch["offline"].assert_not_awaited()
    dispatch["online"].assert_not_awaited()


def test_offline_dispatches_the_selected_sources_for_the_requested_tenant(
    cli_module, resolve_user, dispatch
) -> None:
    result = CliRunner().invoke(
        cli_module.main,
        [
            *("--user-identifier", "paul"),
            *("--source-file", "sources/listen.yaml"),
            *("--uri", "https://x.com/a"),
        ],
    )

    assert result.exit_code == 0, result.output
    cli_module.flush_opik.assert_called_once_with()
    resolve_user.assert_awaited_once_with(None, "paul")
    dispatch["offline"].assert_awaited_once_with(
        user_id=resolve_user.return_value,
        source_files=["sources/listen.yaml"],
        sources=[{"uri": "https://x.com/a", "type": "web"}],
    )


def test_online_dispatches_the_file_and_title_with_extraction(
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
    assert dispatch["online"].await_args.kwargs == {"run_extraction": True}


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
