"""The Modal deploy driver: routing, exit codes, guards, dry run and token redaction.

``modal`` (the shared ``run`` fixture) and the Hugging Face API (``hub``) are
faked, the catalog and the token are this module's own.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner, Result
from pydantic import SecretStr

from tests.unit.models.modal_fixtures import app_row, endpoint_row
from tree.config.app_config import (
    ModalEmbeddingModelConfig,
    ModalLLMModelConfig,
    ModalModelConfig,
    app_config,
)
from tree.models import modal_cli
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_catalog import MODAL_ROUTING_REGION

_BASE = "acme/Embed-Base-1.0"
_EMBED = "acme/embed-tuned"
_LLM = "acme/chat-mini"
_REVISION = "abc123"
_FAKE_TOKEN = "hf_secret123"

_VLLM_SCRIPT = "deploy/modal_vllm_embedding.py"
_SGLANG_SCRIPT = "deploy/modal_sglang_llm.py"
_DEPLOY_VLLM = ["modal", "deploy", _VLLM_SCRIPT]
_DEPLOY_SGLANG = ["modal", "deploy", _SGLANG_SCRIPT]

_NOT_IN_CATALOG = (
    "'the model' is not available for dedicated Endpoints.\n"
    "Models available for dedicated Endpoints:\n"
    f"- {_BASE}\n"
    "- acme/other\n"
)
_NOT_SERVABLE = (
    "The custom model is not a servable checkpoint of base model "
    f"'{_BASE}': hidden_size mismatch"
)


@pytest.fixture
def cli_module() -> ModuleType:
    import scripts.modal_model as module

    return module


@pytest.fixture(autouse=True)
def _workspace(mocker, monkeypatch, tmp_path: Path, hub, cli_module) -> None:
    """Our own catalog, both App scripts present, no token, no Hugging Face."""

    mocker.patch.object(
        app_config.modal,
        "embedding_models",
        [
            ModalEmbeddingModelConfig(
                repo_id=repo_id, revision=_REVISION, native_dimensions=8
            )
            for repo_id in (_BASE, _EMBED)
        ],
    )
    mocker.patch.object(
        app_config.modal, "llm_models", [ModalLLMModelConfig(repo_id=_LLM)]
    )
    mocker.patch.object(cli_module.settings, "hf_token", SecretStr(""))
    (tmp_path / "deploy").mkdir()
    (tmp_path / _VLLM_SCRIPT).touch()
    (tmp_path / _SGLANG_SCRIPT).touch()
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def with_token(mocker, cli_module, _workspace) -> None:
    mocker.patch.object(cli_module.settings, "hf_token", SecretStr(_FAKE_TOKEN))


@pytest.fixture
def invoke(cli_module, caplog) -> Callable[..., tuple[Result, str]]:
    """Run the CLI; return its result and everything the operator could see."""

    def _invoke(*args: str) -> tuple[Result, str]:
        with caplog.at_level(logging.INFO):
            result = CliRunner().invoke(cli_module.main, list(args))
        return result, result.output + "\n".join(r.getMessage() for r in caplog.records)

    return _invoke


def _acting_argvs(run: MagicMock) -> list[list[str]]:
    """Every argv started, minus the guard's read-only ``list --json`` calls."""

    argvs = [call.args[0] for call in run.call_args_list]
    return [argv for argv in argvs if argv[-2:] != ["list", "--json"]]


def _routing_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("Routing ")]


def _answer(
    code: int, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=code, stdout=stdout, stderr=stderr
    )


def _create(name: str, model: str, *custom_weights: str) -> list[str]:
    return [
        *("modal", "endpoint", "create", "--name", name, "--model", model),
        *custom_weights,
        *("--routing-region", MODAL_ROUTING_REGION),
    ]


class TestRouter:
    def test_a_model_modal_accepts_becomes_a_dedicated_endpoint(
        self, invoke, run
    ) -> None:
        result, output = invoke("deploy", "--model", _BASE)

        assert result.exit_code == 0
        assert _acting_argvs(run) == [_create("tree-embed-base-1-0", _BASE)]
        assert run.call_args.kwargs["env"]["MODAL_MODEL"] == _BASE
        assert len(_routing_lines(output)) == 1

    @pytest.mark.parametrize(
        ("model", "name", "app_deploy"),
        [
            (_EMBED, "tree-embed-tuned", _DEPLOY_VLLM),
            (_LLM, "tree-chat-mini", _DEPLOY_SGLANG),
        ],
        ids=["embedding", "llm"],
    )
    def test_a_refused_model_goes_to_the_app_of_its_kind(
        self, invoke, run, model: str, name: str, app_deploy: list[str]
    ) -> None:
        run.state.results = [_answer(1, _NOT_IN_CATALOG), _answer(0)]

        result, output = invoke("deploy", "--model", model)

        assert result.exit_code == 0
        assert _acting_argvs(run) == [_create(name, model), app_deploy]
        assert run.call_args.kwargs["env"]["MODAL_MODEL"] == model
        assert len(_routing_lines(output)) == 1

    def test_a_verdict_split_across_stdout_and_stderr_still_routes(
        self, invoke, run
    ) -> None:
        run.state.results = [
            _answer(1, "'the model' is not available for dedicated", "Endpoints."),
            _answer(0),
        ]

        result, _ = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 0
        assert _acting_argvs(run)[-1] == _DEPLOY_VLLM

    @pytest.mark.usefixtures("with_token")
    def test_a_fine_tune_of_a_catalog_model_becomes_custom_weights(
        self, invoke, run, hub
    ) -> None:
        hub.cards[_EMBED] = {"cardData": {"base_model": _BASE}}
        run.state.results = [_answer(1, _NOT_IN_CATALOG), _answer(0)]

        result, output = invoke("deploy", "--model", _EMBED)

        custom_weights = _create(
            "tree-embed-tuned",
            _BASE,
            *("--custom-hf-repo", _EMBED, "--custom-hf-revision", _REVISION),
        )
        assert result.exit_code == 0
        assert _acting_argvs(run) == [
            _create("tree-embed-tuned", _EMBED),
            [*custom_weights, "--custom-hf-token", _FAKE_TOKEN],
        ]
        assert "--custom-hf-token ***" in output
        assert _FAKE_TOKEN not in output
        assert len(_routing_lines(output)) == 1

    @pytest.mark.usefixtures("with_token")
    def test_weights_the_base_refuses_fall_back_to_a_token_free_app_deploy(
        self, invoke, run, hub
    ) -> None:
        hub.cards[_EMBED] = {"cardData": {"base_model": _BASE}}
        run.state.results = [
            _answer(1, _NOT_IN_CATALOG),
            _answer(1, _NOT_SERVABLE),
            _answer(0),
        ]

        result, output = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 0
        assert len(_acting_argvs(run)) == 3
        assert _acting_argvs(run)[-1] == _DEPLOY_VLLM
        assert _FAKE_TOKEN not in output

    @pytest.mark.parametrize(
        ("base", "refusal"),
        [
            ("acme/not-in-the-list", _NOT_IN_CATALOG),
            (_BASE, "'the model' is not available for dedicated Endpoints."),
        ],
        ids=["base-not-servable", "unparsable-list"],
    )
    def test_custom_weights_are_only_tried_on_a_base_modal_listed(
        self, invoke, run, hub, base: str, refusal: str
    ) -> None:
        hub.cards[_EMBED] = {"cardData": {"base_model": base}}
        run.state.results = [_answer(1, refusal), _answer(0)]

        result, _ = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 0
        assert _acting_argvs(run) == [
            _create("tree-embed-tuned", _EMBED),
            _DEPLOY_VLLM,
        ]

    def test_an_unknown_failure_aborts_and_deploys_no_app(self, invoke, run) -> None:
        run.state.results = [_answer(5, "Quota exceeded.")]

        result, output = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 5
        assert _acting_argvs(run) == [_create("tree-embed-tuned", _EMBED)]
        assert "Quota exceeded." in output
        assert _routing_lines(output) == []

    def test_a_live_app_of_ours_is_redeployed_without_an_endpoint_attempt(
        self, invoke, run
    ) -> None:
        run.state.apps = [app_row("ep-tree-embed-tuned")]

        result, _ = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 0
        assert _acting_argvs(run) == [_DEPLOY_VLLM]

    def test_serving_app_skips_the_endpoint_attempt(self, invoke, run) -> None:
        result, _ = invoke("deploy", "--model", _BASE, "--serving", "app")

        assert result.exit_code == 0
        assert _acting_argvs(run) == [_DEPLOY_VLLM]

    def test_serving_endpoint_turns_a_refusal_into_a_failure(self, invoke, run) -> None:
        run.state.results = [_answer(1, _NOT_IN_CATALOG)]

        result, output = invoke("deploy", "--model", _EMBED, "--serving", "endpoint")

        assert result.exit_code == 1
        assert _acting_argvs(run) == [_create("tree-embed-tuned", _EMBED)]
        assert "is not available for dedicated Endpoints" in output

    def test_a_failing_app_deploy_propagates_modals_exit_code(
        self, invoke, run
    ) -> None:
        run.state.results = [_answer(1, _NOT_IN_CATALOG), _answer(7)]

        result, _ = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 7


class TestUsageErrors:
    @pytest.mark.parametrize("serving", ["vllm", "app "])
    def test_an_unknown_serving_value_exits_two(
        self, invoke, run, serving: str
    ) -> None:
        result, output = invoke("deploy", "--model", _BASE, "--serving", serving)

        assert result.exit_code == 2
        run.assert_not_called()
        assert "endpoint, app" in output

    @pytest.mark.parametrize("command", ["deploy", "stop", "test"])
    def test_an_unknown_model_exits_two_and_lists_the_catalog(
        self, invoke, run, command: str
    ) -> None:
        result, output = invoke(command, "--model", _LLM.upper())

        assert result.exit_code == 2
        run.assert_not_called()
        for repo_id in (_BASE, _EMBED, _LLM):
            assert repo_id in output

    def test_a_missing_app_script_exits_two_and_deploys_nothing(
        self, invoke, run
    ) -> None:
        Path(_SGLANG_SCRIPT).unlink()

        result, output = invoke("deploy", "--model", _LLM, "--serving", "app")

        assert result.exit_code == 2
        assert _acting_argvs(run) == []
        assert _SGLANG_SCRIPT in output


class TestDeployGuard:
    _OVERWRITES = pytest.mark.parametrize(
        ("live", "serving"),
        [
            ("endpoint", ""),
            ("endpoint", "app"),
            ("endpoint", "endpoint"),
            ("app", "endpoint"),
        ],
    )

    @staticmethod
    def _go_live(run: MagicMock, live: str) -> None:
        if live == "endpoint":
            run.state.endpoints = [endpoint_row("tree-embed-tuned")]
        else:
            run.state.apps = [app_row("ep-tree-embed-tuned")]

    @_OVERWRITES
    def test_a_deploy_over_a_live_model_is_refused(
        self, invoke, run, live: str, serving: str
    ) -> None:
        self._go_live(run, live)

        result, _ = invoke("deploy", "--model", _EMBED, "--serving", serving)

        assert result.exit_code == 3
        assert _acting_argvs(run) == []

    @_OVERWRITES
    def test_force_deploys_over_it_with_one_warning(
        self, invoke, run, caplog, live: str, serving: str
    ) -> None:
        self._go_live(run, live)

        result, _ = invoke("deploy", "--model", _EMBED, "--serving", serving, "--force")

        assert result.exit_code == 0
        assert len(_acting_argvs(run)) == 1
        assert [r.levelname for r in caplog.records].count("WARNING") == 1

    def test_an_unreadable_workspace_refuses_unless_forced(self, invoke, run) -> None:
        run.state.list_returncode = 1

        refused, _ = invoke("deploy", "--model", _BASE)
        assert refused.exit_code == 3
        assert _acting_argvs(run) == []

        forced, _ = invoke("deploy", "--model", _BASE, "--force")
        assert forced.exit_code == 0
        assert len(_acting_argvs(run)) == 1

    @pytest.mark.parametrize("name_property", ["endpoint_name", "app_name"])
    @pytest.mark.parametrize(
        "args", [["deploy"], ["deploy", "--force"], ["stop"]], ids=" ".join
    )
    def test_a_name_without_our_prefix_is_never_touched(
        self, invoke, run, mocker, name_property: str, args: list[str]
    ) -> None:
        mocker.patch.object(
            ModalModelConfig, name_property, property(lambda self: "someone-elses")
        )

        result, _ = invoke(*args, "--model", _EMBED)

        assert result.exit_code == 2
        run.assert_not_called()


class TestStop:
    _STOP_ENDPOINT = ["modal", "endpoint", "stop", "-y", "tree-embed-tuned"]
    _STOP_APP = ["modal", "app", "stop", "-y", "ep-tree-embed-tuned"]

    def test_an_endpoint_stop_that_works_is_the_whole_command(
        self, invoke, run
    ) -> None:
        result, _ = invoke("stop", "--model", _EMBED)

        assert result.exit_code == 0
        assert [call.args[0] for call in run.call_args_list] == [self._STOP_ENDPOINT]

    @pytest.mark.usefixtures("with_token")
    @pytest.mark.parametrize("app_code", [0, 4])
    def test_a_failing_endpoint_stop_falls_through_to_the_app(
        self, invoke, run, app_code: int
    ) -> None:
        run.state.results = [_answer(1, "Endpoint not found"), _answer(app_code)]

        result, _ = invoke("stop", "--model", _EMBED)

        assert result.exit_code == app_code
        assert _acting_argvs(run) == [self._STOP_ENDPOINT, self._STOP_APP]

    @pytest.mark.parametrize(
        ("serving", "argv"), [("endpoint", _STOP_ENDPOINT), ("app", _STOP_APP)]
    )
    def test_a_pinned_path_stops_only_that_path(
        self, invoke, run, serving: str, argv: list[str]
    ) -> None:
        run.state.result = _answer(1, "nope")

        result, _ = invoke("stop", "--model", _EMBED, "--serving", serving)

        assert result.exit_code == 1
        assert _acting_argvs(run) == [argv]


class TestDryRun:
    _CREATE = " ".join(_create("tree-embed-tuned", _EMBED))
    _APP = " ".join(_DEPLOY_VLLM)

    @pytest.mark.parametrize(
        ("args", "commands"),
        [
            (["deploy"], [_CREATE, _APP]),
            (["deploy", "--serving", "app"], [_APP]),
            (
                ["stop"],
                [
                    "modal endpoint stop -y tree-embed-tuned",
                    "modal app stop -y ep-tree-embed-tuned",
                ],
            ),
        ],
        ids=["deploy", "deploy-app", "stop"],
    )
    def test_it_names_every_command_and_contacts_nothing(
        self, invoke, run, hub, args: list[str], commands: list[str]
    ) -> None:
        result, output = invoke(*args, "--model", _EMBED, "--dry-run")

        assert result.exit_code == 0
        run.assert_not_called()
        assert hub.requests == []
        for command in commands:
            assert command in output

    def test_the_env_var_alone_is_enough(self, invoke, run, monkeypatch) -> None:
        monkeypatch.setenv(modal_cli.DRY_RUN_ENV, "1")

        result, output = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 0
        run.assert_not_called()
        assert self._CREATE in output


@pytest.mark.usefixtures("with_token")
class TestHfToken:
    def test_a_plain_create_gets_no_token(self, invoke, run) -> None:
        invoke("deploy", "--model", _BASE)

        assert _acting_argvs(run) == [_create("tree-embed-base-1-0", _BASE)]

    def test_a_failing_custom_weights_create_never_leaks_the_token(
        self, invoke, run, hub
    ) -> None:
        hub.cards[_EMBED] = {"cardData": {"base_model": _BASE}}
        run.state.results = [
            _answer(1, _NOT_IN_CATALOG),
            _answer(1, f"bad token {_FAKE_TOKEN}"),
        ]

        result, output = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 1
        assert _FAKE_TOKEN in _acting_argvs(run)[-1]
        assert "bad token ***" in output
        assert "--custom-hf-token ***" in output
        assert _FAKE_TOKEN not in output

    def test_a_missing_modal_cli_exits_two_with_the_install_command(
        self, invoke, run
    ) -> None:
        run.state.error = FileNotFoundError(2, "No such file or directory: 'modal'")

        result, output = invoke("deploy", "--model", _EMBED)

        assert result.exit_code == 2
        assert "--extra modal" in output

    def test_only_the_endpoint_create_is_captured(self, invoke, run) -> None:
        """The router reads the create's verdict; an App deploy streams its build."""

        run.state.results = [_answer(1, _NOT_IN_CATALOG), _answer(0)]

        invoke("deploy", "--model", _EMBED)

        create, app_deploy = run.call_args_list[-2:]
        assert create.kwargs["capture_output"] is True
        assert app_deploy.kwargs["capture_output"] is False


class TestSmokeTestCommand:
    @pytest.fixture(autouse=True)
    def wait(self, mocker, cli_module, _workspace) -> MagicMock:
        return mocker.patch.object(cli_module, "wait_until_live")

    @pytest.fixture(autouse=True)
    def smoke(self, mocker, cli_module) -> dict[str, AsyncMock]:
        return {
            _EMBED: mocker.patch.object(cli_module, "smoke_test", new=AsyncMock()),
            _LLM: mocker.patch.object(cli_module, "chat_smoke_test", new=AsyncMock()),
        }

    @pytest.mark.parametrize(
        ("model", "other"), [(_EMBED, _LLM), (_LLM, _EMBED)], ids=["embedding", "llm"]
    )
    def test_the_kind_picks_the_smoke_test(
        self, invoke, smoke: dict[str, AsyncMock], model: str, other: str
    ) -> None:
        result, _ = invoke("test", "--model", model)

        assert result.exit_code == 0
        smoke[model].assert_awaited_once_with(model)
        smoke[other].assert_not_awaited()

    def test_an_endpoint_that_never_goes_live_is_not_smoke_tested(
        self, invoke, wait: MagicMock, smoke: dict[str, AsyncMock]
    ) -> None:
        wait.side_effect = ModelError("still provisioning")

        result, output = invoke("test", "--model", _EMBED)

        assert result.exit_code == 1
        assert "still provisioning" in output
        smoke[_EMBED].assert_not_awaited()

    @pytest.mark.parametrize("model", [_EMBED, _LLM], ids=["embedding", "llm"])
    @pytest.mark.parametrize("error", [ModelError, ExtractionError])
    def test_a_failing_smoke_test_exits_one_with_its_message(
        self,
        invoke,
        smoke: dict[str, AsyncMock],
        model: str,
        error: type[Exception],
    ) -> None:
        smoke[model].side_effect = error("expected 8 dims, got 4")

        result, output = invoke("test", "--model", model)

        assert result.exit_code == 1
        assert "expected 8 dims, got 4" in output

    @pytest.mark.parametrize(
        ("token", "error", "hints"),
        [
            ("", ExtractionError("server said 403 Forbidden"), 1),
            (_FAKE_TOKEN, ExtractionError("server said 403 Forbidden"), 0),
            ("", ExtractionError("health check answered 503"), 0),
            ("", ModelError("Modal answered 401: the Proxy token is wrong"), 0),
        ],
        ids=["gated", "gated-with-token", "cold-start", "wrong-proxy-token"],
    )
    def test_the_gated_repo_hint_needs_a_gated_failure_and_no_token(
        self,
        invoke,
        mocker,
        cli_module,
        smoke: dict[str, AsyncMock],
        token: str,
        error: Exception,
        hints: int,
    ) -> None:
        mocker.patch.object(cli_module.settings, "hf_token", SecretStr(token))
        smoke[_EMBED].side_effect = error

        _, output = invoke("test", "--model", _EMBED)

        assert _hint_count(output) == hints


def _hint_count(output: str) -> int:
    return output.count("private or gated Hugging Face repo")


@pytest.mark.parametrize(
    ("answer", "hints"),
    [
        (_answer(1, stderr="GatedRepoError: access to model is restricted"), 1),
        (_answer(1, "Quota exceeded."), 0),
    ],
    ids=["gated", "quota"],
)
def test_a_failed_deploy_hints_at_a_token_only_when_gated(
    invoke, run, answer: Any, hints: int
) -> None:
    run.state.results = [answer]

    _, output = invoke("deploy", "--model", _EMBED)

    assert _hint_count(output) == hints
