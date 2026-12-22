"""``scripts/hook_session_end.py``: a ``SessionEnd`` hook must never block the exit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock

import pytest
from click.testing import CliRunner

from tree.mcp.hooks import HookInput

_APP_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.hook_session_end as module

    return module


@pytest.fixture
def mock_run(mocker, cli_module) -> AsyncMock:
    return mocker.patch.object(
        cli_module, "run", new_callable=AsyncMock, return_value=0
    )


@pytest.mark.parametrize("stdin", ["{}", ""], ids=["empty-json", "blank"])
def test_stdin_without_a_session_exits_zero(cli_module, stdin: str) -> None:
    result = CliRunner().invoke(cli_module.main, [], input=stdin)

    assert result.exit_code == 0


def test_runs_with_no_env_file_variables() -> None:
    """The hook command loads no ``.env``, so the script must boot without one."""

    completed = subprocess.run(
        [sys.executable, "scripts/hook_session_end.py", "tree-memory"],
        input="{}",
        capture_output=True,
        text=True,
        cwd=_APP_ROOT,
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "")},
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_the_session_goes_to_the_server_of_the_cwds_mcp_json(
    cli_module, mock_run, tmp_path: Path
) -> None:
    (tmp_path / ".mcp.json").write_text("{}", encoding="utf-8")
    payload = json.dumps({"session_id": "abc", "cwd": str(tmp_path)})

    CliRunner().invoke(cli_module.main, ["other-server"], input=payload)

    mock_run.assert_awaited_once_with(
        HookInput(session_id="abc", cwd=str(tmp_path)),
        tmp_path / ".mcp.json",
        "other-server",
    )


def test_a_cwd_without_mcp_json_falls_back_to_this_checkout(
    cli_module, mock_run, tmp_path: Path
) -> None:
    CliRunner().invoke(cli_module.main, [], input=json.dumps({"cwd": str(tmp_path)}))

    assert mock_run.await_args.args[1].is_file()
