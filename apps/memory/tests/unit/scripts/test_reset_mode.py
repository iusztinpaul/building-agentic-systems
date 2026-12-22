"""``scripts/reset_mode.py`` drops EVERY user's memory, so it is a dry run by default."""

from __future__ import annotations

import logging
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner

from tree.config.settings import MongoSettings
from tree.db import ModeResetReport


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.reset_mode as module

    return module


@pytest.fixture
def reset(mocker, cli_module) -> AsyncMock:
    """The reset itself, faked, on a plain local ``mongodb://`` target."""

    mocker.patch.object(
        cli_module.settings,
        "mongo",
        MongoSettings(mongo_scheme="mongodb", mongo_host="localhost"),
    )
    client = MagicMock()
    client.close = AsyncMock()
    mocker.patch.object(cli_module, "AsyncMongoClient", return_value=client)

    async def _report(
        _client: object, database: str, *, env_target: str, dry_run: bool
    ) -> ModeResetReport:
        return ModeResetReport(
            env_target=env_target,
            target="mongodb://localhost:27017",
            database=database,
            configured_mode="rag",
            dropped={"memory": 118, "memory_clusters": 47},
            kept={"documents": 36, "users": 25},
            pending_documents=36,
            dry_run=dry_run,
        )

    return mocker.patch.object(
        cli_module, "reset_memory_mode", new_callable=AsyncMock, side_effect=_report
    )


def _dropped(reset: AsyncMock) -> bool:
    return any(not call.kwargs["dry_run"] for call in reset.await_args_list)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--env-target", "local", "--confirm", ""],
        ["--env-target", "prod", "--confirm", "prod"],
        ["--env-target", "prod", "--confirm", "YES"],
    ],
    ids=["bare", "empty", "target-name", "wrong-case"],
)
def test_anything_but_yes_is_a_dry_run_that_exits_one(
    cli_module, reset, args: list[str]
) -> None:
    result = CliRunner().invoke(cli_module.main, args)

    assert result.exit_code == 1
    reset.assert_awaited_once()
    assert not _dropped(reset)


@pytest.mark.parametrize("env_target", ["local", "prod"])
def test_yes_drops_on_any_target(cli_module, reset, env_target: str) -> None:
    result = CliRunner().invoke(
        cli_module.main, ["--env-target", env_target, "--confirm", "yes"]
    )

    assert result.exit_code == 0, result.output
    assert _dropped(reset)


def test_the_dry_run_shows_the_target_and_every_count(
    cli_module, reset, caplog
) -> None:
    with caplog.at_level(logging.INFO):
        CliRunner().invoke(cli_module.main, [])

    for evidence in ("mongodb://localhost:27017", "118", "47", "36", "25"):
        assert evidence in caplog.text


@pytest.mark.parametrize(
    ("env_target", "scheme", "warned"),
    [
        ("local", "mongodb", False),
        ("prod", "mongodb", True),
        ("local", "mongodb+srv", True),
    ],
)
def test_an_atlas_uri_warns_prod_whatever_the_env_target_says(
    mocker, cli_module, reset, caplog, env_target: str, scheme: str, warned: bool
) -> None:
    mocker.patch.object(
        cli_module.settings,
        "mongo",
        MongoSettings(mongo_scheme=scheme, mongo_host="tree.example.net"),
    )

    CliRunner().invoke(cli_module.main, ["--env-target", env_target])

    assert ("PROD" in caplog.text) is warned
