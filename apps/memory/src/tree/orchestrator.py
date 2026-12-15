"""
Prefect workflow orchestrator.

Single source of truth for the workflow deployment topology (:data:`_DEPLOYMENT_SPECS`),
consumed by two execution models that must never drift apart:

* **Local serve** (``make memory-serve-workflows`` → :func:`serve_deployments`):
  registers AND executes the deployments from LOCAL code via the in-process
  Prefect runner, against whatever ``PREFECT_API_URL`` points at (the local
  Prefect server in dev — ``make local-start``). Used for development.

* **Cloud managed** (:func:`deploy_cloud_pipelines`): registers the deployments
  on Prefect **Cloud** bound to a Prefect **Managed** work pool, with flow code
  pulled from the GitHub repo at run time. Prefect hosts the workers, so
  submitted runs execute without any self-hosted process. Provisioned by
  ``deploy/prefect_pipelines_setup.py`` (``up``); kept in sync by the CD path
  (``deploy/prefect_pipelines.py``), which only pushes code/spec updates.

Every flow exposes ``user_id``: the worker deployments REQUIRE it, the end-to-end
``online-pipeline`` / ``offline-pipeline`` default it to ``None`` (= every active
user). Trigger a deployment with, e.g.::

    prefect deployment run offline-pipeline/offline-pipeline \\
        -p user_id=507f1f77bcf86cd799439011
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

# Prefect Cloud managed-pool defaults (provisioned by deploy/prefect_pipelines_setup.py).
MANAGED_WORK_POOL = "tree-managed"
# Secret block holding the GitHub PAT Prefect uses to clone this private repo.
PAT_BLOCK_NAME = "tree-github-pat"
# The managed-run image. Pin Python 3.14 — the default (``3-latest``) is 3.12,
# and ``tree-memory`` is ``requires-python >= 3.14`` so the per-run install fails
# on anything older. ``prefect-client`` (slim) matches the pool's default flavor.
MANAGED_IMAGE = "prefecthq/prefect-client:3-python3.14"


class _GitRepoWithPipInstall(GitRepository):
    """``GitRepository`` whose pull steps ALSO ``pip install`` the cloned package.

    Prefect Managed loads the flow's entrypoint module after the pull steps but
    before our code runs, and ``env``/``PYTHONPATH`` against the clone doesn't make
    the src-layout ``tree`` package importable. So after the ``git_clone`` step we
    add a ``pip install ./apps/memory`` step (run in the clone dir): it installs
    ``tree`` + its now-slim ``[project.dependencies]`` (the heavy
    ``sentence-transformers``/``modal`` backends are in the opt-in ``local-models``
    extra, NOT pulled), so ``import tree`` works at flow load.

    Security: the clone authenticates via the :data:`PAT_BLOCK_NAME` Secret block
    (a block REFERENCE in the pull step, resolved at run time — never a literal),
    and the install runs on the local clone, so no token lands in any pip URL,
    deployment config, or run log. ``to_pull_step`` may return a list (Prefect
    splices it into the deployment's pull steps verbatim).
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
                    # ``--ignore-requires-python``: on bleeding-edge Python 3.14 some
                    # pure-Python deps (e.g. beanie 2.0.1) still declare
                    # ``requires_python <3.14``, so pip filters them out ("No
                    # matching distribution"). The pinned set IS 3.14-compatible
                    # (uv installs + the suite passes on 3.14); the flag tells pip
                    # to install past the stale metadata.
                    "script": "pip install --ignore-requires-python ./apps/memory",
                    "stream_output": True,
                }
            },
        ]


@dataclass(frozen=True)
class _DeploymentSpec:
    """One deployment's topology — shared by the local-serve and cloud paths.

    ``flow`` is the imported flow object (used for local ``to_deployment`` and as
    the ``from_source`` accessor). ``entrypoint`` is the repo-relative
    ``path:function`` Prefect's managed worker loads after cloning the repo.
    ``cron`` (+ optional ``schedule_parameters``) attaches ONE schedule to the
    deployment whose runs override the flow's default parameters — e.g.
    ``offline-pipeline``'s nightly cron passes ``source_files=["sources/listen.yaml"]``.
    ``cron_active`` false registers that schedule paused.
    ``activated`` false
    withholds a deployment the current config has no use for (e.g. dream in
    ``rag`` mode); it is computed from ``app_config`` when the spec is built.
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
        """The deployment's schedule list, or ``None`` when it has no cron.

        Each schedule carries ``schedule_parameters`` so scheduled runs differ
        from manual ones (Prefect overrides only the listed params; the rest fall
        back to the flow defaults).
        """

        if self.cron is None:
            return None
        return [
            Cron(
                self.cron, active=self.cron_active, parameters=self.schedule_parameters
            )
        ]


# All 5 specs below are the CORE set, exactly filling Prefect's free-tier cap of
# 5 deployments per workspace. ``dream-consolidation-all-users`` is activated only
# in ``graphrag`` mode: it consolidates the knowledge graph, which ``rag`` mode
# never builds, so a ``rag`` deployment registers the other 4. Indexing gave its slot back when
# it became an inline subflow, and ``dream-consolidation-all-users`` took it. A
# 6th deployment must displace one of these, or be ``activated`` only where the
# budget allows it (a paid plan or a self-hosted server).
# Deployable subsets, keyed by the pipeline-identity tag every spec already
# carries — so a group never drifts from the specs it selects. NOTE the groups do
# NOT partition: ``online-pipeline`` / ``offline-pipeline`` carry BOTH identity
# tags (they span data + memory), so they belong to BOTH groups — a
# ``down --groups data`` OR ``--groups memory`` deletes them, and the next ``up``
# restores them.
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
        # Nightly: ingests the polled listen feeds for ALL active users (no
        # ``user_id``) AND extracts + indexes them, so nightly documents never sit
        # PENDING. It also clusters (UMAP + HDBSCAN, no LLM), so the Embedding
        # map's 2D coordinates trail the corpus by at most a day; an unchanged
        # corpus is skipped before any vector is loaded.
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
    """The deployments to register: the activated core specs.

    Drops every spec with ``activated=False`` (dream in ``rag`` mode).

    ``groups`` narrows the set to whole pipelines by their identity tag —
    ``("data",)`` keeps the ``data-pipeline``-tagged specs, ``("memory",)`` keeps
    the extraction worker + dream. Indexing left the groups with its deployment:
    it is now an inline subflow of extraction / ``online-pipeline``, so it needs no
    registration to run. The groups do NOT partition: the e2e
    ``online-pipeline`` / ``offline-pipeline`` carry BOTH tags and so are selected
    by EITHER group. Empty (the default) deploys everything.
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
    """Build the LOCAL-serve ``RunnerDeployment`` set (local code, no work pool).

    Consumed by :func:`serve_deployments` (``make memory-serve-workflows``). The
    deployments run from local code via the in-process runner — the dev loop,
    pointed at the local Prefect server (``make local-start``).
    """

    return [
        spec.flow.to_deployment(
            name=spec.name, tags=spec.tags, schedules=spec.schedules()
        )
        for spec in _active_deployment_specs()
    ]


def serve_deployments(limit: int) -> None:
    """Register and serve every workflow deployment with admission control.

    ``limit`` is forwarded to ``prefect.serve`` — admission control (ADR-002 §4)
    capping concurrent flow runs near ``concurrency.voyage_rpm`` so we never admit
    more runs than the shared embed budget can feed. Configures Opik once at
    startup (no-op without ``OPIK_API_KEY``).
    """

    configure_opik()
    serve(*build_deployments(), limit=limit)


def github_repo() -> str:
    """The ``<owner>/<repo>`` this checkout's ``origin`` remote points at.

    Read from git so a fork deploys its own code with nothing to configure, on a
    laptop and in the fork's CD alike. Accepts HTTPS and SSH remotes; any token
    embedded in the remote URL is dropped.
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
    """Deploy every pipeline to Prefect Cloud, bound to a Managed work pool.

    Flow code is pulled from :func:`github_repo` at ``git_ref`` (a branch like ``main``
    or a commit SHA) using the GitHub PAT in the :data:`PAT_BLOCK_NAME` Secret
    block; :class:`_GitRepoWithPipInstall` adds a ``pip install`` pull step so the
    managed run can import ``tree``. ``job_env`` is the managed-run environment
    (``job_variables.env``) — typically :func:`managed_env_templates`, whose
    secret/config values are ``{{ prefect.blocks.secret.* }}`` /
    ``{{ prefect.variables.* }}`` references resolved at run time. So this carries
    no raw secrets and the CD path needs only the Prefect API creds. ``groups``
    (see :data:`DEPLOYMENT_GROUPS`) narrows the deploy to one pipeline family;
    empty deploys all. Returns the deployment ids.

    Synchronous: all the Prefect ``Flow``/``Secret`` helpers are sync in 3.6.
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


# Runtime config the managed flows need in their environment, mapped to a Prefect
# store seeded by ``prefect_pipelines_setup.py up`` from the operator's env.
# :func:`managed_env_templates` turns each into a ``{{ ... }}`` reference resolved
# at run time, so the deployment (and the CD path that re-applies it) never carries
# a raw value. ``(store_name, ENV_VAR, is_secret)`` — secrets → ``Secret`` blocks
# (hyphenated names); non-secret config → ``Variable``s (lowercase/underscore).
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
    """The ``job_variables.env`` for managed runs — a STATIC template mapping.

    Every secret/config value is a ``{{ prefect.blocks.secret.* }}`` or
    ``{{ prefect.variables.* }}`` reference Prefect resolves at run time, so this
    reads NO environment and carries NO raw secrets — both ``up`` and the CD path
    apply the identical mapping. (No ``PYTHONPATH`` needed: ``tree`` is
    pip-installed by :func:`worker_pip_packages`, not imported off the clone.)
    """

    env: dict[str, str] = {"MCP_SKIP_INDEX_BOOTSTRAP": "true"}
    for store_name, var, is_secret in RUNTIME_CONFIG:
        if is_secret:
            env[var] = "{{ prefect.blocks.secret.%s }}" % store_name
        else:
            env[var] = "{{ prefect.variables.%s }}" % store_name
    return env


def deployment_full_names(groups: tuple[str, ...] = ()) -> list[str]:
    """``flow_name/deployment_name`` for each managed deployment.

    The id Prefect addresses a deployment by — used by
    ``deploy/prefect_pipelines_setup.py`` to read/delete them in ``status`` /
    ``down`` without re-listing the topology. ``groups`` narrows the set exactly
    as in :func:`deploy_cloud_pipelines`, so all four verbs share one selector.
    """

    return [
        f"{spec.flow.name}/{spec.name}" for spec in _active_deployment_specs(groups)
    ]


def _git_ref_kwarg(git_ref: str) -> dict[str, str]:
    """Route ``git_ref`` to ``commit_sha`` (40-char hex) or ``branch`` for
    :class:`GitRepository` — a clone can pin a commit OR track a branch."""

    is_sha = len(git_ref) == 40 and all(
        c in "0123456789abcdef" for c in git_ref.lower()
    )
    return {"commit_sha": git_ref} if is_sha else {"branch": git_ref}


if __name__ == "__main__":
    serve_deployments(app_config.concurrency.runner_global_limit)
