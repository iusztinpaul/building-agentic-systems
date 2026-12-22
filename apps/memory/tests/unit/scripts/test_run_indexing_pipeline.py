"""``scripts/run_indexing_pipeline.py`` dispatches the indexing phase alone."""

from __future__ import annotations

import logging
from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

_OVERRIDES = [
    "TREE_MODELS__SEARCH_EMBEDDING__PROVIDER",
    "TREE_MODAL__WARMUP_DEADLINE_S",
]


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.run_indexing_pipeline as module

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


def test_it_dispatches_only_the_indexing_phase_for_the_requested_tenant(
    cli_module, resolve_user, dispatch
) -> None:
    result = CliRunner().invoke(cli_module.main, ["--user-identifier", "paul"])

    assert result.exit_code == 0, result.output
    resolve_user.assert_awaited_once_with(None, "paul")
    dispatch.assert_awaited_once_with(
        user_id=resolve_user.return_value,
        run_data=False,
        run_extraction=False,
        run_indexing=True,
    )


def test_a_model_override_set_in_this_shell_warns_and_still_dispatches(
    cli_module, dispatch, monkeypatch, caplog
) -> None:
    for name in _OVERRIDES:
        monkeypatch.setenv(name, "1")

    with caplog.at_level(logging.WARNING, logger="tree.cli"):
        CliRunner().invoke(cli_module.main, [])

    assert all(name in caplog.text for name in _OVERRIDES)
    dispatch.assert_awaited_once()
