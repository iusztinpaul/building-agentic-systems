import dataclasses
import importlib
import inspect

import prefect
import pytest

from tree import orchestrator
from tree.config.app_config import app_config
from tree.config.sources import LISTEN_PATH

_SPECS = orchestrator._DEPLOYMENT_SPECS
_DREAM = "dream-consolidation-all-users"
_FREE_TIER_DEPLOYMENT_CAP = 5


@pytest.fixture(autouse=True)
def _all_specs_activated(mocker) -> None:
    """The shipped memory mode may deactivate a spec."""

    mocker.patch.object(
        orchestrator,
        "_DEPLOYMENT_SPECS",
        [dataclasses.replace(spec, activated=True) for spec in _SPECS],
    )


def _names(groups: tuple[str, ...]) -> set[str]:
    return {name.split("/")[1] for name in orchestrator.deployment_full_names(groups)}


def test_the_deployments_fit_the_prefect_free_tier() -> None:
    names = [spec.name for spec in _SPECS]

    assert len(set(names)) == len(names) <= _FREE_TIER_DEPLOYMENT_CAP


@pytest.mark.parametrize("spec", _SPECS, ids=lambda spec: spec.name)
def test_the_cloud_entrypoint_is_the_flow_served_locally(
    spec: orchestrator._DeploymentSpec,
) -> None:
    """Prefect resolves the path at run time, so a stale one fails only in Cloud."""

    path, _, function = spec.entrypoint.partition(":")
    module = path.removeprefix("apps/memory/src/").removesuffix(".py")

    assert getattr(importlib.import_module(module.replace("/", ".")), function) is (
        spec.flow
    )


def test_serving_caps_the_concurrent_runs(mocker) -> None:
    serve = mocker.patch("tree.orchestrator.serve")

    orchestrator.serve_deployments(limit=4)

    call = inspect.signature(prefect.serve).bind(
        *serve.call_args.args, **serve.call_args.kwargs
    )
    assert call.arguments["limit"] == 4
    assert "kwargs" not in call.arguments
    assert {deployment.name for deployment in call.arguments["args"]} == _names(())


def test_only_dream_follows_the_memory_mode() -> None:
    activated = {spec.name: spec.activated for spec in _SPECS}

    assert activated.pop(_DREAM) is (app_config.memory.mode == "graphrag")
    assert all(activated.values())


def test_a_deactivated_spec_is_neither_served_nor_deployed(mocker) -> None:
    mocker.patch.object(
        orchestrator,
        "_DEPLOYMENT_SPECS",
        [dataclasses.replace(spec, activated=spec.name != _DREAM) for spec in _SPECS],
    )

    served = {deployment.name for deployment in orchestrator.build_deployments()}

    assert served == _names(()) == {spec.name for spec in _SPECS} - {_DREAM}


def test_only_the_offline_pipeline_and_dream_run_on_a_schedule() -> None:
    """A worker fired on a timer would run outside its coordinator."""

    scheduled = {
        deployment.name: (schedule.schedule.cron, schedule.active)
        for deployment in orchestrator.build_deployments()
        for schedule in deployment.schedules or []
    }

    assert scheduled == {
        "offline-pipeline": (
            app_config.prefect.offline_cron,
            app_config.prefect.offline_cron_active,
        ),
        _DREAM: (app_config.dream.cron, True),
    }


def test_the_nightly_run_ingests_only_the_polled_feeds_and_clusters() -> None:
    (schedule,) = [
        schedule
        for deployment in orchestrator.build_deployments()
        if deployment.name == "offline-pipeline"
        for schedule in deployment.schedules
    ]

    assert schedule.parameters == {
        "source_files": [str(LISTEN_PATH)],
        "run_clustering": True,
    }


@pytest.mark.parametrize("cron_active", [True, False])
def test_pausing_a_cron_registers_its_schedule_as_inactive(cron_active: bool) -> None:
    (scheduled, *_) = [spec for spec in _SPECS if spec.cron]

    (schedule,) = dataclasses.replace(scheduled, cron_active=cron_active).schedules()

    assert schedule.active is cron_active


def test_deploying_binds_every_spec_to_the_managed_pool(mocker) -> None:
    mocker.patch("tree.orchestrator.Secret")
    mocker.patch.object(orchestrator, "github_repo", return_value="reader/fork")
    flow = mocker.Mock()
    flow.deploy.side_effect = lambda name, **_: f"id-of-{name}"
    mocker.patch.object(prefect.Flow, "from_source", return_value=flow)
    job_env = {"VOYAGE_API_KEY": "{{ prefect.blocks.secret.tree-voyage-api-key }}"}

    ids = orchestrator.deploy_cloud_pipelines(
        work_pool_name="pool", git_ref="main", job_env=job_env
    )

    assert set(ids) == {f"id-of-{name}" for name in _names(())}
    for call in flow.deploy.call_args_list:
        assert call.kwargs["work_pool_name"] == "pool"
        assert call.kwargs["job_variables"] == {
            "env": job_env,
            "image": orchestrator.MANAGED_IMAGE,
        }


def test_a_group_selects_its_own_worker_and_the_shared_pipelines() -> None:
    data, memory = _names(("data",)), _names(("memory",))

    assert data - memory == {"data-etl-worker"}
    assert memory - data == {"memory-extract-etl-worker", _DREAM}
    assert data & memory == {"online-pipeline", "offline-pipeline"}
    assert data | memory == _names(("data", "memory")) == _names(())


def test_an_unknown_group_raises_instead_of_deploying_nothing() -> None:
    with pytest.raises(ValueError, match="Unknown deployment group"):
        orchestrator.deployment_full_names(("dta",))
