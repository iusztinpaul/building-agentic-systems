"""``scripts/reset_embeddings.py`` empties vectors, so it writes only with ``--yes``."""

from __future__ import annotations

from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.reset_embeddings as module

    return module


@pytest.fixture
def resolve_user(mocker, cli_module) -> AsyncMock:
    return mocker.patch.object(
        cli_module,
        "resolve_user_id",
        new_callable=AsyncMock,
        return_value=PydanticObjectId(),
    )


@pytest.fixture
def reset(mocker, cli_module, resolve_user) -> AsyncMock:
    mocker.patch.object(cli_module, "init_mongodb", new_callable=AsyncMock)
    return mocker.patch.object(
        cli_module, "reset_embeddings", new_callable=AsyncMock, return_value=1842
    )


@pytest.mark.parametrize(
    ("args", "dry_run", "exit_code"),
    [([], True, 1), (["--yes"], False, 0)],
    ids=["dry-run", "confirmed"],
)
def test_it_writes_only_when_confirmed(
    cli_module, reset, args: list[str], dry_run: bool, exit_code: int
) -> None:
    result = CliRunner().invoke(cli_module.main, args)

    assert result.exit_code == exit_code
    reset.assert_awaited_once()
    assert reset.await_args.kwargs["dry_run"] is dry_run


def test_only_the_requested_tenant_is_reset(cli_module, reset, resolve_user) -> None:
    CliRunner().invoke(cli_module.main, ["--user-identifier", "paul", "--yes"])

    resolve_user.assert_awaited_once_with(None, "paul")
    assert resolve_user.return_value in reset.await_args.args
