"""The Prefect deployments of the memory app.

:data:`_DEPLOYMENT_SPECS` feeds both the local serve and the deploy to Prefect
Cloud, so the two cannot drift apart.
"""

import contextlib
import io
import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prefect import Flow, serve
from prefect.blocks.system import Secret
from prefect.runner.storage import GitRepository
from prefect.schedules import Cron

from tree.config.app_config import app_config
from tree.data.offline_pipeline import data_etl_worker
from tree.offline import TAGS_OFFLINE_PIPELINE, offline_pipeline
from tree.online import TAGS_ONLINE_PIPELINE, online_pipeline
from tree.memory.graph.consolidation.dream import dream_consolidation_all_users
from tree.memory.pipeline import memory_extract_etl_worker
from tree.config.constants import (
    TAGS_DATA_OFFLINE,
    TAGS_EXTRACTION,
    TAG_DATA_PIPELINE,
    TAG_MEMORY_PIPELINE,
)
from tree.observability import configure_opik

logger = logging.getLogger(__name__)

MANAGED_WORK_POOL = "tree-managed"
PAT_BLOCK_NAME = "tree-github-pat"
MANAGED_IMAGE = "prefecthq/prefect-client:3-python3.14"


class _GitRepoWithPipInstall(GitRepository):
    """``GitRepository`` whose pull steps also install the cloned package.

    Prefect Managed imports the flow's entrypoint right after the pull steps, and a
    ``PYTHONPATH`` into the clone does not make the src-layout ``tree`` package
    importable. The install runs on the local clone, so the access token never
    reaches a pip URL or a log.

    ``--ignore-requires-python`` is needed because some dependencies, such as
    beanie 2.0.1, declare ``requires_python <3.14`` although they work on 3.14.
    """

    CLONE_DIR = "repo"

    def to_pull_step(self) -> list:  # type: ignore[override]
        clone = super().to_pull_step()
        clone_step = clone[0] if isinstance(clone, list) else clone
        clone_step[next(iter(clone_step))]["clone_directory_name"] = self.CLONE_DIR
        return [
            clone_step,
            {
                "prefect.deployments.steps.run_shell_script": {
                    "directory": self.CLONE_DIR,
                    "script": "pip install --ignore-requires-python ./apps/memory",
                    "stream_output": True,
                }
            },
        ]


@dataclass(frozen=True)
class _DeploymentSpec:
    """One deployment, used by the local serve and by the cloud deploy.

    ``entrypoint`` is the ``path:function``, relative to the repository root, that
    the managed worker loads. ``schedule_parameters`` override the flow defaults on
    scheduled runs only. ``cron_active=False`` registers the schedule paused, and
    ``activated=False`` leaves the deployment out.
    """

    flow: Flow
    name: str
    entrypoint: str
    tags: list[str]
    cron: str | None = None
    cron_active: bool = True
    schedule_parameters: dict[str, Any] = field(default_factory=dict)
    activated: bool = True

    def schedules(self) -> list[Cron] | None:
        if self.cron is None:
            return None
        return [
            Cron(
                self.cron, active=self.cron_active, parameters=self.schedule_parameters
            )
        ]


DEPLOYMENT_GROUPS: dict[str, str] = {
    "data": TAG_DATA_PIPELINE,
    "memory": TAG_MEMORY_PIPELINE,
}

_DEPLOYMENT_SPECS: list[_DeploymentSpec] = [
    _DeploymentSpec(
        data_etl_worker,
        "data-etl-worker",
        "apps/memory/src/tree/data/offline_pipeline.py:data_etl_worker",
        TAGS_DATA_OFFLINE,
    ),
    _DeploymentSpec(
        memory_extract_etl_worker,
        "memory-extract-etl-worker",
        "apps/memory/src/tree/memory/pipeline.py:memory_extract_etl_worker",
        TAGS_EXTRACTION,
    ),
    _DeploymentSpec(
        online_pipeline,
        "online-pipeline",
        "apps/memory/src/tree/online.py:online_pipeline",
        TAGS_ONLINE_PIPELINE,
    ),
    _DeploymentSpec(
        offline_pipeline,
        "offline-pipeline",
        "apps/memory/src/tree/offline.py:offline_pipeline",
        TAGS_OFFLINE_PIPELINE,
        cron=app_config.prefect.offline_cron,
        cron_active=app_config.prefect.offline_cron_active,
        schedule_parameters={
            "source_files": ["sources/listen.yaml"],
            "run_clustering": True,
        },
    ),
    _DeploymentSpec(
        dream_consolidation_all_users,
        "dream-consolidation-all-users",
        "apps/memory/src/tree/memory/graph/consolidation/dream.py:dream_consolidation_all_users",
        ["memory-pipeline", "dream", "consolidation"],
        cron=app_config.dream.cron,
        activated=app_config.memory.mode == "graphrag",
    ),
]


def _active_deployment_specs(groups: tuple[str, ...] = ()) -> list[_DeploymentSpec]:
    """Return the activated deployments, narrowed to ``groups`` when given.

    The specs fill Prefect's free-tier cap of five deployments per workspace, so a
    sixth one must replace another. The dream deployment is activated only in
    ``graphrag`` mode, because ``rag`` mode builds no knowledge graph.

    The groups overlap. ``online-pipeline`` and ``offline-pipeline`` belong to both,
    so ``down --groups data`` also deletes them for the memory group.
    """

    specs = [s for s in _DEPLOYMENT_SPECS if s.activated]
    if not groups:
        return specs
    unknown = set(groups) - set(DEPLOYMENT_GROUPS)
    if unknown:
        raise ValueError(
            f"Unknown deployment group(s): {sorted(unknown)}. "
            f"Valid: {sorted(DEPLOYMENT_GROUPS)}"
        )
    wanted = {DEPLOYMENT_GROUPS[g] for g in groups}
    return [s for s in specs if wanted & set(s.tags)]


def build_deployments() -> list:
    return [
        spec.flow.to_deployment(
            name=spec.name, tags=spec.tags, schedules=spec.schedules()
        )
        for spec in _active_deployment_specs()
    ]


def serve_deployments(limit: int) -> None:
    """Serve the deployments with at most ``limit`` concurrent flow runs.

    The limit keeps the admitted runs within the shared
    ``concurrency.embedding_rpm`` budget.
    """

    configure_opik()
    serve(*build_deployments(), limit=limit)


def github_repo() -> str:
    """Return the ``<owner>/<repo>`` of the ``origin`` remote.

    It is read from git so that a fork deploys its own code without configuration.
    """

    result = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(
        r"(?:^|[@/])(?:www\.)?github\.com[^:/]*(?::\d+)?[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$",
        result.stdout.strip(),
    )
    if match is None:
        raise RuntimeError(
            "Cannot tell which GitHub repository to deploy from: the `origin` "
            "remote is missing or is not on github.com. Check `git remote -v`."
        )
    return match.group(1)


def deploy_cloud_pipelines(
    *,
    work_pool_name: str,
    git_ref: str,
    job_env: dict[str, str],
    groups: tuple[str, ...] = (),
) -> list[str]:
    """Deploy the pipelines to a Prefect Managed work pool and return their ids.

    ``git_ref`` is a branch or a commit SHA. ``job_env`` comes from
    :func:`managed_env_templates`, so the deployment stores no secret.
    :data:`MANAGED_IMAGE` pins Python 3.14, because the default image runs 3.12 and
    ``tree-memory`` does not install on it.
    """

    url = f"https://github.com/{github_repo()}.git"
    logger.info("Deploying the code of %s @ %s", url, git_ref)
    source = _GitRepoWithPipInstall(
        url=url,
        **_git_ref_kwarg(git_ref),
        credentials={"access_token": Secret.load(PAT_BLOCK_NAME)},
    )
    job_variables = {"env": job_env, "image": MANAGED_IMAGE}

    deployment_ids: list[str] = []
    for spec in _active_deployment_specs(groups):
        flow = spec.flow.from_source(source=source, entrypoint=spec.entrypoint)
        with contextlib.redirect_stdout(io.StringIO()):
            deployment_id = flow.deploy(
                name=spec.name,
                work_pool_name=work_pool_name,
                tags=spec.tags,
                schedules=spec.schedules(),
                job_variables=job_variables,
                build=False,
                push=False,
                ignore_warnings=True,
                print_next_steps=False,
            )
        logger.info("Deployed %s to %s", spec.name, work_pool_name)
        deployment_ids.append(str(deployment_id))
    return deployment_ids


RUNTIME_CONFIG: list[tuple[str, str, bool]] = [
    ("tree-mongo-password", "MONGO_INITDB_ROOT_PASSWORD", True),
    ("tree-google-api-key", "GOOGLE_API_KEY", True),
    ("tree-voyage-api-key", "VOYAGE_API_KEY", True),
    ("tree-brightdata-api-key", "BRIGHTDATA_API_KEY", True),
    ("tree-opik-api-key", "OPIK_API_KEY", True),
    ("tree_mongo_scheme", "MONGO_SCHEME", False),
    ("tree_mongo_host", "MONGO_HOST", False),
    ("tree_mongo_port", "MONGO_PORT", False),
    ("tree_mongo_username", "MONGO_INITDB_ROOT_USERNAME", False),
    ("tree_mongo_database", "MONGO_INITDB_DATABASE", False),
    ("tree_brightdata_unlocker_zone", "BRIGHTDATA_UNLOCKER_ZONE", False),
    ("tree_brightdata_serp_zone", "BRIGHTDATA_SERP_ZONE", False),
    ("tree_opik_workspace", "OPIK_WORKSPACE", False),
    ("tree_opik_project_name", "OPIK_PROJECT_NAME", False),
]


def managed_env_templates() -> dict[str, str]:
    """Build the ``job_variables.env`` of the managed runs.

    Each value refers to a Secret block or a Variable that
    ``prefect_pipelines_setup.py up`` creates. Prefect resolves it at run time.
    """

    env: dict[str, str] = {"MCP_SKIP_INDEX_BOOTSTRAP": "true"}
    for store_name, var, is_secret in RUNTIME_CONFIG:
        if is_secret:
            env[var] = "{{ prefect.blocks.secret.%s }}" % store_name
        else:
            env[var] = "{{ prefect.variables.%s }}" % store_name
    return env


def deployment_full_names(groups: tuple[str, ...] = ()) -> list[str]:
    """Return the ``flow_name/deployment_name`` ids that Prefect uses."""

    return [
        f"{spec.flow.name}/{spec.name}" for spec in _active_deployment_specs(groups)
    ]


def _git_ref_kwarg(git_ref: str) -> dict[str, str]:
    is_sha = len(git_ref) == 40 and all(
        c in "0123456789abcdef" for c in git_ref.lower()
    )
    return {"commit_sha": git_ref} if is_sha else {"branch": git_ref}


if __name__ == "__main__":
    serve_deployments(app_config.concurrency.runner_global_limit)
