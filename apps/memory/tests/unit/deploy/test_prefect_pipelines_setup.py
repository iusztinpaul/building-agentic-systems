from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import click
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from tree import orchestrator
from tree.config.settings import MongoSettings, Settings

_SCRIPT = (
    pathlib.Path(__file__).resolve().parents[3]
    / "deploy"
    / "prefect_pipelines_setup.py"
)
_spec = importlib.util.spec_from_file_location("prefect_pipelines_setup", _SCRIPT)
_setup = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
assert _spec is not None and _spec.loader is not None
sys.modules["prefect_pipelines_setup"] = _setup
_spec.loader.exec_module(_setup)


def test_managed_runs_install_the_package_from_the_clone() -> None:
    url = "https://github.com/reader/building-agentic-systems.git"
    repo = orchestrator._GitRepoWithPipInstall(url=url, branch="main")

    clone, install = repo.to_pull_step()

    (clone_step,) = clone.values()
    (install_step,) = install.values()
    assert clone_step["repository"] == url
    assert install_step["directory"] == clone_step["clone_directory_name"]
    assert "pip install" in install_step["script"]


def test_every_credential_reaches_managed_runs_through_a_secret_block() -> None:
    fields = {**Settings.model_fields, **MongoSettings.model_fields}
    env = orchestrator.managed_env_templates()

    for store_name, variable, _ in orchestrator.RUNTIME_CONFIG:
        is_credential = fields[variable.lower()].annotation is SecretStr
        kind = "blocks.secret" if is_credential else "variables"
        assert env[variable] == f"{{{{ prefect.{kind}.{store_name} }}}}"


@pytest.mark.parametrize(
    ("git_ref", "expected"),
    [
        ("main", {"branch": "main"}),
        (
            "0123abcd" * 5,
            {"commit_sha": "0123abcd" * 5},
        ),
        ("z" * 40, {"branch": "z" * 40}),
    ],
)
def test_only_a_full_commit_sha_pins_a_commit(
    git_ref: str, expected: dict[str, str]
) -> None:
    assert orchestrator._git_ref_kwarg(git_ref) == expected


def _git_init(path: pathlib.Path, origin: str | None) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if origin is not None:
        subprocess.run(
            ["git", "-C", str(path), "remote", "add", "origin", origin], check=True
        )


class TestGithubRepo:
    """Deployments clone whatever ``origin`` is, so a fork runs its own code."""

    @pytest.mark.parametrize(
        "origin",
        [
            "https://github.com/reader/my.fork.git",
            "https://github.com/reader/my.fork",
            "https://github.com/reader/my.fork/",
            "https://user:ghp_token@github.com/reader/my.fork.git",
            "git@github.com:reader/my.fork.git",
            "git@github.com-work:reader/my.fork.git",
            "ssh://git@github.com:22/reader/my.fork.git",
        ],
    )
    def test_reads_owner_and_repo_from_origin(
        self, mocker, tmp_path: pathlib.Path, origin: str
    ) -> None:
        _git_init(tmp_path, origin)
        mocker.patch.object(orchestrator, "__file__", str(tmp_path / "module.py"))

        assert orchestrator.github_repo() == "reader/my.fork"

    @pytest.mark.parametrize(
        "origin", [None, "git@gitlab.com:reader/fork.git", "https://notgithub.com/a/b"]
    )
    def test_raises_when_origin_is_not_on_github(
        self, mocker, tmp_path: pathlib.Path, origin: str | None
    ) -> None:
        _git_init(tmp_path, origin)
        mocker.patch.object(orchestrator, "__file__", str(tmp_path / "module.py"))

        with pytest.raises(RuntimeError, match="git remote -v"):
            orchestrator.github_repo()

    def test_the_deployed_source_is_the_origin_repo(self, mocker) -> None:
        mocker.patch.object(orchestrator, "github_repo", return_value="reader/fork")
        mocker.patch.object(orchestrator.Secret, "load")
        mocker.patch.object(orchestrator, "_active_deployment_specs", return_value=[])
        source = mocker.patch.object(orchestrator, "_GitRepoWithPipInstall")

        orchestrator.deploy_cloud_pipelines(
            work_pool_name="pool", git_ref="main", job_env={}
        )

        assert source.call_args.kwargs["url"] == "https://github.com/reader/fork.git"


class TestVerifyPatAccess:
    @pytest.fixture(autouse=True)
    def _fork(self, mocker) -> None:
        mocker.patch.object(_setup, "github_repo", return_value="reader/fork")

    def test_passes_when_repo_is_reachable(self, mocker) -> None:
        mocker.patch.object(
            _setup.httpx, "get", return_value=mocker.Mock(status_code=200)
        )

        _setup._verify_pat_access("ghp_ok")

    def test_raises_actionable_error_when_repo_not_accessible(self, mocker) -> None:
        mocker.patch.object(
            _setup.httpx, "get", return_value=mocker.Mock(status_code=404)
        )

        with pytest.raises(
            click.ClickException, match="repos/reader/fork .*Contents: Read-only"
        ):
            _setup._verify_pat_access("ghp_no_access")


class TestGroupsSelector:
    """``--groups`` scopes the deploy and a typo in it changes nothing."""

    def _run(self, mocker, args: list[str]):
        mocker.patch.object(_setup, "_seed_config_stores")
        mocker.patch.object(_setup, "_ensure_work_pool", new=mocker.AsyncMock())
        mocker.patch.object(_setup, "_ensure_embedding_limit", new=mocker.AsyncMock())
        deploy = mocker.patch.object(_setup, "deploy_cloud_pipelines", return_value=[])
        result = CliRunner().invoke(_setup.cli, args, env={"GROUPS": ""})
        return result, deploy

    @pytest.mark.parametrize(
        ("args", "groups"), [(["up", "--groups", "data"], ("data",)), (["up"], ())]
    )
    def test_up_deploys_the_selected_groups(
        self, mocker, args: list[str], groups: tuple[str, ...]
    ) -> None:
        result, deploy = self._run(mocker, args)

        assert result.exit_code == 0, result.output
        assert deploy.call_args.kwargs["groups"] == groups

    def test_unknown_group_fails_before_any_side_effect(self, mocker) -> None:
        result, deploy = self._run(mocker, ["up", "--groups", "dta"])

        assert result.exit_code != 0
        assert "Unknown deployment group" in result.output
        deploy.assert_not_called()
        _setup._seed_config_stores.assert_not_called()


class TestEnsureEmbeddingLimit:
    @pytest.fixture
    def client(self, mocker) -> AsyncMock:
        client = mocker.AsyncMock()
        client.__aenter__.return_value = client
        mocker.patch.object(_setup, "get_client", return_value=client)
        return client

    async def test_the_limit_refills_embedding_rpm_slots_per_minute(
        self, client: AsyncMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(_setup.app_config.concurrency, "embedding_rpm", 3)

        await _setup._ensure_embedding_limit()

        client.upsert_global_concurrency_limit_by_name.assert_awaited_once_with(
            _setup.EMBEDDING_LIMIT, limit=3, slot_decay_per_second=0.05
        )

    async def test_an_already_deleted_legacy_limit_is_fine(
        self, client: AsyncMock
    ) -> None:
        delete = client.delete_global_concurrency_limit_by_name
        delete.side_effect = _setup.ObjectNotFound(http_exc=Exception("absent"))

        await _setup._ensure_embedding_limit()

        delete.assert_awaited_once_with(_setup.LEGACY_EMBEDDING_LIMIT)


class TestSeedConfigStores:
    def test_requires_github_pat(self, mocker, monkeypatch) -> None:
        monkeypatch.delenv("GITHUB_PAT", raising=False)
        mocker.patch.object(_setup, "_placeholder_env_vars", return_value=[])
        mocker.patch.object(_setup, "Secret")
        mocker.patch.object(_setup, "Variable")

        with pytest.raises(click.ClickException, match="GITHUB_PAT"):
            _setup._seed_config_stores()

    def test_refuses_env_example_placeholders(self, mocker, monkeypatch) -> None:
        monkeypatch.setenv("GITHUB_PAT", "ghp_token")
        monkeypatch.setenv("BRIGHTDATA_API_KEY", "your-brightdata-api-key")
        mock_secret = mocker.patch.object(_setup, "Secret")

        with pytest.raises(click.ClickException, match="BRIGHTDATA_API_KEY"):
            _setup._seed_config_stores()

        mock_secret.assert_not_called()

    def test_credentials_are_saved_as_secrets_never_as_variables(
        self, mocker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for _, variable, is_secret in orchestrator.RUNTIME_CONFIG:
            monkeypatch.setenv(variable, "credential" if is_secret else "plain")
        monkeypatch.setenv("GITHUB_PAT", "credential")
        mocker.patch.object(_setup, "_verify_pat_access")
        secret = mocker.patch.object(_setup, "Secret")
        variable = mocker.patch.object(_setup, "Variable")

        _setup._seed_config_stores()

        saved = {call.args[0] for call in secret.return_value.save.call_args_list}
        written = {call.args[0]: call.args[1] for call in variable.set.call_args_list}
        stores = {name for name, _, _ in orchestrator.RUNTIME_CONFIG}
        assert orchestrator.PAT_BLOCK_NAME in saved
        assert saved | set(written) == stores | {orchestrator.PAT_BLOCK_NAME}
        assert set(written.values()) == {"plain"}


def _clone_step(**ref: str) -> list[dict]:
    return [{"prefect.deployments.steps.git_clone": {"repository": "r", **ref}}]


class TestGitRefOfPullSteps:
    @pytest.mark.parametrize(
        ("pull_steps", "expected"),
        [
            (_clone_step(commit_sha="5f5225f" + "0" * 33), "commit:5f5225f"),
            (_clone_step(branch="main"), "branch:main"),
            (
                [{"prefect.deployments.steps.run_shell_script": {}}],
                "<no git_clone step>",
            ),
            (None, "<no git_clone step>"),
        ],
    )
    def test_names_the_ref_the_clone_checks_out(
        self, pull_steps: list[dict] | None, expected: str
    ) -> None:
        assert _setup._git_ref(pull_steps) == expected


class _FakePrefectClient:
    """The reads ``status`` makes, over an in-memory set of deployments."""

    def __init__(
        self, deployments: dict[str, list[dict]], has_limit: bool = True
    ) -> None:
        self._has_limit = has_limit
        self._flows: dict = {}
        self._by_name: dict = {}
        for full_name, pull_steps in deployments.items():
            flow_name, name = full_name.split("/")
            flow_id = uuid4()
            self._flows[flow_id] = SimpleNamespace(name=flow_name)
            self._by_name[full_name] = SimpleNamespace(
                name=name,
                flow_id=flow_id,
                work_pool_name=orchestrator.MANAGED_WORK_POOL,
                pull_steps=pull_steps,
            )

    async def __aenter__(self) -> _FakePrefectClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def read_work_pool(self, name: str) -> SimpleNamespace:
        return SimpleNamespace(name=name, type="prefect:managed", status="READY")

    async def read_global_concurrency_limit_by_name(self, name: str) -> SimpleNamespace:
        if not self._has_limit:
            raise _setup.ObjectNotFound(http_exc=Exception(name))
        return SimpleNamespace(
            name=name, limit=3, slot_decay_per_second=0.05, active=True
        )

    async def read_deployment_by_name(self, full_name: str) -> SimpleNamespace:
        try:
            return self._by_name[full_name]
        except KeyError:
            raise _setup.ObjectNotFound(http_exc=Exception(full_name)) from None

    async def read_deployments(self, **filters: object) -> list[SimpleNamespace]:
        return list(self._by_name.values())

    async def read_flow(self, flow_id: object) -> SimpleNamespace:
        return self._flows[flow_id]


class TestStatus:
    """``status`` is how an operator checks what CD left on Prefect Cloud."""

    _ORPHAN = "data-etl-coordinator/data-etl-coordinator"

    def _run(
        self,
        mocker,
        deployments: dict[str, list[dict]],
        args: list[str],
        has_limit: bool = True,
    ):
        mocker.patch.object(
            _setup,
            "get_client",
            return_value=_FakePrefectClient(deployments, has_limit=has_limit),
        )
        return CliRunner().invoke(_setup.cli, ["status", *args], env={"GROUPS": ""})

    def _every_spec(self, pull_steps: list[dict]) -> dict[str, list[dict]]:
        return {name: pull_steps for name in orchestrator.deployment_full_names()}

    def test_flags_a_missing_embedding_limit(self, mocker) -> None:
        result = self._run(
            mocker, self._every_spec(_clone_step(branch="main")), [], has_limit=False
        )

        assert result.exit_code == 0, result.output
        assert f"limit: {_setup.EMBEDDING_LIMIT} <missing" in result.output

    def test_flags_a_deployment_no_spec_owns_as_an_orphan(self, mocker) -> None:
        deployments = self._every_spec(_clone_step(branch="main"))
        deployments[self._ORPHAN] = _clone_step(branch="main")

        result = self._run(mocker, deployments, [])

        assert result.exit_code == 0, result.output
        assert f"{self._ORPHAN}: ORPHAN" in result.output
        assert result.output.count("ORPHAN") == 1

    def test_a_group_scoped_status_does_not_flag_the_other_group(self, mocker) -> None:
        result = self._run(
            mocker, self._every_spec(_clone_step(branch="main")), ["--groups", "data"]
        )

        assert result.exit_code == 0, result.output
        assert "ORPHAN" not in result.output
        assert "dream-consolidation-all-users" not in result.output
