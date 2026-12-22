"""``scripts/run_memory_pipeline.py``: document selectors and an extraction dispatch."""

from __future__ import annotations

import logging
from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

_OVERRIDES = [
    "TREE_MODELS__LLM__PROVIDER",
    "TREE_MODAL__REQUEST_TIMEOUT_S",
    "TREE_EXTRACTION__NUM_SHARDS",
]


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.run_memory_pipeline as module

    return module


@pytest.fixture
def resolve_user(mocker, cli_module) -> AsyncMock:
    return mocker.patch.object(
        cli_module,
        "connect_and_resolve_user",
        new_callable=AsyncMock,
        return_value=PydanticObjectId(),
    )


@pytest.fixture
def dispatch(mocker, cli_module, resolve_user) -> AsyncMock:
    mocker.patch.object(cli_module, "wait_for_dispatch", new_callable=AsyncMock)
    mocker.patch.object(cli_module, "flush_opik")
    return mocker.patch.object(
        cli_module, "dispatch_offline_pipeline", new_callable=AsyncMock
    )


def test_online_without_a_selector_is_a_usage_error(cli_module, dispatch) -> None:
    result = CliRunner().invoke(cli_module.main, ["--mode", "online"])

    assert result.exit_code == 2
    dispatch.assert_not_awaited()


@pytest.mark.parametrize(
    ("args", "document_ids", "source_uris"),
    [
        ([], None, None),
        (["--doc-ids", " , "], None, None),
        (["--mode", "online", "--doc-ids", "68a1, 68b2,"], ["68a1", "68b2"], None),
        (["--mode", "online", "--source-uris", "a, b,"], None, ["a", "b"]),
    ],
    ids=["every-pending-document", "blank", "doc-ids", "source-uris"],
)
def test_it_dispatches_the_selected_documents_without_the_data_phase(
    cli_module,
    resolve_user,
    dispatch,
    args: list[str],
    document_ids: list[str] | None,
    source_uris: list[str] | None,
) -> None:
    result = CliRunner().invoke(cli_module.main, [*args, "--user-identifier", "paul"])

    assert result.exit_code == 0, result.output
    resolve_user.assert_awaited_once_with(None, "paul")
    dispatch.assert_awaited_once_with(
        user_id=resolve_user.return_value,
        document_ids=document_ids,
        source_uris=source_uris,
        run_data=False,
    )


def test_an_override_set_in_this_shell_warns_and_still_dispatches(
    cli_module, dispatch, monkeypatch, caplog
) -> None:
    for name in _OVERRIDES:
        monkeypatch.setenv(name, "1")

    with caplog.at_level(logging.WARNING, logger="tree.cli"):
        CliRunner().invoke(cli_module.main, [])

    assert all(name in caplog.text for name in _OVERRIDES)
    dispatch.assert_awaited_once()
