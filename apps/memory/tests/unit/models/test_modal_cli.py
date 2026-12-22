"""Unit tests for :mod:`tree.models.modal_cli`: the rails around the CLI.

The ``run`` fixture replaces ``subprocess.run`` and lifts the suite-wide dry
run.
"""

import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from tests.unit.models.modal_fixtures import app_row, endpoint_row
from tree.config.app_config import ModalLLMModelConfig
from tree.models import modal_warmup
from tree.models.exceptions import ModelError
from tree.models.modal_cli import (
    DRY_RUN_ENV,
    ModalGuardError,
    assert_owned_name,
    endpoint_status,
    existing_kind,
    guard_deploy,
    run_modal,
    wait_until_live,
)

_ENTRY = ModalLLMModelConfig(repo_id="acme/llm")
_ENDPOINT = _ENTRY.endpoint_name
_APP = _ENTRY.app_name
_FAKE_TOKEN = "hf_secret123"
_TOKEN_ARGV = ["modal", "endpoint", "create", "--custom-hf-token", _FAKE_TOKEN]

_UNREADABLE_LISTS = pytest.mark.parametrize(
    "state",
    [
        {"list_returncode": 1},
        {"list_stdout": "not json"},
        {"list_stdout": "{}"},
        {"list_stdout": ""},
    ],
    ids=["failed", "not-json", "not-a-list", "empty"],
)


def _set(run: MagicMock, state: dict[str, Any]) -> None:
    for name, value in state.items():
        setattr(run.state, name, value)


class TestAssertOwnedName:
    @pytest.mark.parametrize("name", [_ENDPOINT, _APP])
    def test_the_names_this_project_derives_are_ours(self, name: str) -> None:
        assert_owned_name(name, "deploy")

    @pytest.mark.parametrize(
        "name", ["qwen3", "ep-qwen3", "ep-treex", "my-tree-model", ""]
    )
    @pytest.mark.parametrize("action", ["deploy", "stop"])
    def test_a_foreign_name_is_refused(self, name: str, action: Any) -> None:
        with pytest.raises(ModelError, match=f"Refusing to {action} '{name}'"):
            assert_owned_name(name, action)


class TestExistingKind:
    @pytest.mark.parametrize(
        ("endpoints", "apps", "kind"),
        [
            ([], [], "none"),
            ([endpoint_row(_ENDPOINT)], [app_row(_APP)], "endpoint"),
            ([endpoint_row(_ENDPOINT, status="provisioning")], [], "endpoint"),
            ([], [app_row(_APP)], "app"),
            ([], [app_row(_APP, state="stopped")], "none"),
            ([], [app_row(_APP, state="stopping...")], "none"),
            ([], [app_row(_APP, state="stopped"), app_row(_APP)], "app"),
            ([endpoint_row("llm")], [app_row("ep-llm")], "none"),
        ],
        ids=[
            "empty",
            "endpoint-wins",
            "provisioning",
            "app",
            "stopped",
            "stopping",
            "stopped-then-live",
            "foreign",
        ],
    )
    def test_finds_what_a_deploy_would_overwrite(
        self,
        run: MagicMock,
        endpoints: list[dict[str, Any]],
        apps: list[dict[str, Any]],
        kind: str,
    ) -> None:
        _set(run, {"endpoints": endpoints, "apps": apps})

        assert existing_kind(_ENTRY) == kind

    @_UNREADABLE_LISTS
    def test_an_unreadable_list_is_not_an_empty_workspace(
        self, run: MagicMock, state: dict[str, Any]
    ) -> None:
        _set(run, state)

        with pytest.raises(ModalGuardError, match="could not list Modal endpoints"):
            existing_kind(_ENTRY)

    def test_a_dry_run_is_not_an_empty_workspace(
        self, run: MagicMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(DRY_RUN_ENV, "1")

        with pytest.raises(ModalGuardError, match="dry run"):
            existing_kind(_ENTRY)


class TestGuardDeploy:
    @pytest.mark.parametrize(
        ("target", "existing", "blocked_by"),
        [
            ("endpoint", "none", None),
            ("endpoint", "endpoint", _ENDPOINT),
            ("endpoint", "app", _APP),
            ("app", "none", None),
            ("app", "endpoint", _ENDPOINT),
            ("app", "app", None),
        ],
    )
    def test_refuses_an_overwrite_unless_forced(
        self,
        run: MagicMock,
        caplog: pytest.LogCaptureFixture,
        target: Any,
        existing: str,
        blocked_by: str | None,
    ) -> None:
        """Only an App deploy over our own App is a plain update."""

        if existing == "endpoint":
            run.state.endpoints = [endpoint_row(_ENDPOINT)]
        elif existing == "app":
            run.state.apps = [app_row(_APP)]

        if blocked_by is None:
            guard_deploy(_ENTRY, target, False, path=target)
        else:
            with pytest.raises(ModalGuardError, match=f"'{blocked_by}' already"):
                guard_deploy(_ENTRY, target, False, path=target)

        with caplog.at_level(logging.WARNING):
            guard_deploy(_ENTRY, target, True, path=target)
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert len(warnings) == (0 if blocked_by is None else 1)

    def test_a_kind_already_read_costs_no_second_lookup(self, run: MagicMock) -> None:
        with pytest.raises(ModalGuardError):
            guard_deploy(_ENTRY, "app", False, path="app", kind="endpoint")

        run.assert_not_called()

    def test_an_unreadable_list_refuses_unless_forced(self, run: MagicMock) -> None:
        run.state.list_returncode = 1

        with pytest.raises(ModalGuardError):
            guard_deploy(_ENTRY, "app", False, path="app")
        guard_deploy(_ENTRY, "app", True, path="app")


class TestEndpointStatus:
    def test_reads_our_row_only(self, run: MagicMock) -> None:
        foreign = endpoint_row("llm", status="live")
        run.state.endpoints = [foreign]
        assert endpoint_status(_ENTRY) is None

        run.state.endpoints = [foreign, endpoint_row(_ENDPOINT, status="provisioning")]
        assert endpoint_status(_ENTRY) == "provisioning"

    @_UNREADABLE_LISTS
    def test_an_unreadable_list_does_not_stop_the_smoke_test(
        self, run: MagicMock, state: dict[str, Any]
    ) -> None:
        _set(run, state)

        assert endpoint_status(_ENTRY) is None


class _Wait:
    """A clock that only sleeping advances. Each sleep applies the next of
    ``states`` to the fake CLI."""

    def __init__(self, run: MagicMock, *states: dict[str, Any]) -> None:
        self.sleeps: list[float] = []
        self._run = run
        self._states = list(states)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self._states:
            _set(self._run, self._states.pop(0))

    def clock(self) -> float:
        return sum(self.sleeps)


def _row(status: str) -> dict[str, Any]:
    return {"endpoints": [endpoint_row(_ENDPOINT, status=status)]}


class TestWaitUntilLive:
    @pytest.fixture(autouse=True)
    def _schedule(self, mocker: MockerFixture) -> None:
        mocker.patch.object(modal_warmup, "INITIAL_INTERVAL_S", 2.0)
        mocker.patch.object(modal_warmup, "BACKOFF_FACTOR", 2.0)
        mocker.patch.object(modal_warmup, "MAX_INTERVAL_S", 5.0)

    def test_polls_on_the_health_pollers_schedule_until_live(
        self, run: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        pending = _row("provisioning")
        _set(run, pending)
        wait = _Wait(run, pending, pending, pending, _row("live"))

        with caplog.at_level(logging.INFO):
            wait_until_live(_ENTRY, sleep=wait.sleep, clock=wait.clock)

        assert wait.sleeps == [2.0, 4.0, 5.0, 5.0]
        assert f"Live: {_ENDPOINT} after 16s" in caplog.text

    def test_gives_up_at_the_deadline(self, run: MagicMock) -> None:
        _set(run, _row("provisioning"))
        wait = _Wait(run)

        with pytest.raises(ModelError, match="still provisioning after 10s"):
            wait_until_live(_ENTRY, deadline_s=10.0, sleep=wait.sleep, clock=wait.clock)

        assert wait.sleeps == [2.0, 4.0, 5.0]

    @pytest.mark.parametrize("state", [{"endpoints": []}, _row("live"), _row("failed")])
    def test_does_not_wait_for_anything_but_provisioning(
        self, run: MagicMock, state: dict[str, Any]
    ) -> None:
        _set(run, state)
        wait = _Wait(run)

        wait_until_live(_ENTRY, sleep=wait.sleep, clock=wait.clock)

        assert wait.sleeps == []

    @pytest.mark.parametrize(
        "state",
        [{"list_returncode": 1}, {"endpoints": []}, _row("failed")],
        ids=["unreadable", "vanished", "failed"],
    )
    def test_a_wait_that_never_read_live_does_not_claim_it(
        self, run: MagicMock, caplog: pytest.LogCaptureFixture, state: dict[str, Any]
    ) -> None:
        _set(run, _row("provisioning"))
        wait = _Wait(run, state)

        with caplog.at_level(logging.INFO):
            wait_until_live(_ENTRY, sleep=wait.sleep, clock=wait.clock)

        assert wait.sleeps == [2.0]
        assert "Live:" not in caplog.text


class TestRunModal:
    @pytest.mark.parametrize(("env", "flag"), [("0", True), ("1", False)])
    def test_a_dry_run_starts_no_process_and_logs_a_redacted_argv(
        self,
        run: MagicMock,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
        env: str,
        flag: bool,
    ) -> None:
        monkeypatch.setenv(DRY_RUN_ENV, env)

        with caplog.at_level(logging.INFO):
            assert run_modal(_TOKEN_ARGV, dry_run=flag) is None

        run.assert_not_called()
        assert "--custom-hf-token ***" in caplog.text
        assert _FAKE_TOKEN not in caplog.text

    @pytest.mark.parametrize("env", ["", "0"])
    def test_an_empty_or_zero_env_var_runs_the_command(
        self, run: MagicMock, monkeypatch: pytest.MonkeyPatch, env: str
    ) -> None:
        """``check=True`` would put the argv, token included, in the error."""

        monkeypatch.setenv(DRY_RUN_ENV, env)

        assert run_modal(_TOKEN_ARGV) is not None

        assert run.call_args.args == (_TOKEN_ARGV,)
        assert run.call_args.kwargs["check"] is False

    def test_a_missing_cli_never_leaks_the_argv(
        self, run: MagicMock, caplog: pytest.LogCaptureFixture
    ) -> None:
        run.state.error = FileNotFoundError(2, "No such file or directory: 'modal'")

        with pytest.raises(ModelError, match="CLI is not installed") as exc_info:
            run_modal(_TOKEN_ARGV)

        assert _FAKE_TOKEN not in str(exc_info.value)
        assert _FAKE_TOKEN not in caplog.text
