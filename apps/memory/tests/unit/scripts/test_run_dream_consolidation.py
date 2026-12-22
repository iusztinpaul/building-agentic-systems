"""``scripts/run_dream_consolidation.py``: the deployment it triggers and its warning."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

_OVERRIDES = [
    "TREE_DREAM__DRY_RUN",
    "TREE_MODELS__LLM__PROVIDER",
    "TREE_MODAL__REQUEST_TIMEOUT_S",
]


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.run_dream_consolidation as module

    return module


@pytest.fixture
def prefect_client(mocker, cli_module) -> MagicMock:
    """A Prefect client whose one run is already completed."""

    completed = SimpleNamespace(
        is_final=lambda: True, is_completed=lambda: True, name="Completed"
    )
    client = MagicMock()
    client.read_deployment_by_name = AsyncMock(return_value=SimpleNamespace(id="d-1"))
    client.create_flow_run_from_deployment = AsyncMock(
        return_value=SimpleNamespace(id=uuid4())
    )
    client.read_logs = AsyncMock(return_value=[])
    client.read_flow_run = AsyncMock(return_value=SimpleNamespace(state=completed))

    @asynccontextmanager
    async def _context() -> AsyncIterator[MagicMock]:
        yield client

    mocker.patch.object(cli_module, "get_client", side_effect=_context)
    return client


async def test_an_override_set_in_this_shell_warns_and_still_dispatches(
    cli_module, prefect_client, monkeypatch, caplog
) -> None:
    """A ``dream.dry_run`` typed here would otherwise mutate the graph silently."""

    for name in _OVERRIDES:
        monkeypatch.setenv(name, "true")

    with caplog.at_level(logging.WARNING, logger="tree.cli"):
        await cli_module._run()

    assert all(name in caplog.text for name in _OVERRIDES)
    prefect_client.create_flow_run_from_deployment.assert_awaited_once()


async def test_it_triggers_a_deployment_the_orchestrator_serves(
    cli_module, prefect_client
) -> None:
    from tree.orchestrator import _DEPLOYMENT_SPECS

    await cli_module._run()

    (deployment_name,) = prefect_client.read_deployment_by_name.await_args.args
    assert deployment_name in {
        f"{spec.flow.name}/{spec.name}" for spec in _DEPLOYMENT_SPECS
    }
