"""``scripts/run_clustering_pipeline.py`` dispatches the clustering phase alone."""

from __future__ import annotations

import logging
from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.run_clustering_pipeline as module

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


def test_it_dispatches_only_the_clustering_phase_for_the_requested_tenant(
    cli_module, resolve_user, dispatch
) -> None:
    result = CliRunner().invoke(cli_module.main, ["--user-identifier", "paul"])

    assert result.exit_code == 0, result.output
    resolve_user.assert_awaited_once_with(None, "paul")
    dispatch.assert_awaited_once_with(
        user_id=resolve_user.return_value,
        run_data=False,
        run_extraction=False,
        run_indexing=False,
        run_clustering=True,
    )


def test_a_clustering_override_set_in_this_shell_warns_and_still_dispatches(
    cli_module, dispatch, monkeypatch, caplog
) -> None:
    name = "TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE"
    monkeypatch.setenv(name, "5")

    with caplog.at_level(logging.WARNING, logger="tree.cli"):
        CliRunner().invoke(cli_module.main, [])

    assert name in caplog.text
    dispatch.assert_awaited_once()
