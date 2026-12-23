"""Provision the Prefect Cloud side of the pipelines.

Needs ``PREFECT_API_URL``, ``PREFECT_API_KEY``, a ``GITHUB_PAT`` that can read this
repository, and the app's own environment variables, which ``up`` copies into
Prefect blocks and variables.

Do not run ``make memory-serve-workflows`` against the same Prefect Cloud
workspace. It registers the same deployment names and overwrites these
deployments. Run ``up`` or ``update`` to restore them.
"""

from __future__ import annotations

import asyncio
import logging
import os

import click
import httpx
from prefect.blocks.system import Secret
from prefect.client.orchestration import PrefectClient, get_client
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.client.schemas.filters import WorkPoolFilter, WorkPoolFilterName
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound
from prefect.variables import Variable

from tree.config.app_config import app_config
from tree.logging import init_logger
from tree.models.throttle import EMBEDDING_LIMIT, LEGACY_EMBEDDING_LIMIT
from tree.orchestrator import (
    MANAGED_WORK_POOL,
    PAT_BLOCK_NAME,
    RUNTIME_CONFIG,
    deploy_cloud_pipelines,
    deployment_full_names,
    github_repo,
    managed_env_templates,
)

init_logger()
logger = logging.getLogger(__name__)

MANAGED_POOL_TYPE = "prefect:managed"
GITHUB_PAT_ENV = "GITHUB_PAT"
OPTIONAL_RUNTIME_ENV = frozenset(
    {"OPIK_API_KEY", "OPIK_WORKSPACE", "OPIK_PROJECT_NAME"}
)
ENV_EXAMPLE_PLACEHOLDER_PREFIXES = ("your-", "required-only-in-prod")


def _verify_pat_access(pat: str) -> None:
    """Fail early when the PAT cannot read the repository.

    Without this check, a bad token shows up only as ``git clone`` exit code 128.
    """

    api_repo = f"https://api.github.com/repos/{github_repo()}"
    resp = httpx.get(
        api_repo,
        headers={
            "Authorization": f"Bearer {pat}",
            "Accept": "application/vnd.github+json",
        },
        timeout=15.0,
    )
    if resp.status_code != httpx.codes.OK:
        raise click.ClickException(
            f"{GITHUB_PAT_ENV} cannot access {api_repo} (HTTP "
            f"{resp.status_code}). Prefect Managed must CLONE this repo. "
            "Use a CLASSIC PAT with the 'repo' scope, OR a FINE-GRAINED PAT whose "
            "Resource owner is the repo owner, with this repository selected and "
            "'Contents: Read-only' permission."
        )


def _placeholder_env_vars() -> list[str]:
    names = [GITHUB_PAT_ENV, *(var for _, var, _ in RUNTIME_CONFIG)]
    return [
        var
        for var in names
        if os.environ.get(var, "").startswith(ENV_EXAMPLE_PLACEHOLDER_PREFIXES)
    ]


def _seed_config_stores() -> None:
    """Copy the runtime config and the GitHub PAT from the environment into Prefect."""

    placeholders = _placeholder_env_vars()
    if placeholders:
        raise click.ClickException(
            "Replace the .env.example placeholders before deploying: "
            + ", ".join(placeholders)
        )

    pat = os.environ.get(GITHUB_PAT_ENV)
    if not pat:
        raise click.ClickException(
            f"Set {GITHUB_PAT_ENV} (a GitHub PAT with read access to the "
            "repo) so Prefect Managed can clone the flow code."
        )
    _verify_pat_access(pat)
    Secret(value=pat).save(PAT_BLOCK_NAME, overwrite=True)
    logger.info("Saved Secret block %s (GitHub PAT)", PAT_BLOCK_NAME)

    for store_name, var, is_secret in RUNTIME_CONFIG:
        value = os.environ.get(var, "")
        if not value and var not in OPTIONAL_RUNTIME_ENV:
            logger.warning("Env %s is empty; seeding %s blank", var, store_name)
        if is_secret:
            Secret(value=value).save(store_name, overwrite=True)
        else:
            Variable.set(store_name, value, overwrite=True)
    logger.info("Seeded %d runtime config store(s).", len(RUNTIME_CONFIG))


async def _ensure_work_pool(name: str) -> None:
    """Create the managed work pool if it is missing.

    The free tier allows one work pool, and Prefect checks that limit before it
    checks for a duplicate. Creating an existing pool returns 403 and not 409,
    so this function reads first.
    """

    async with get_client() as client:
        try:
            await client.read_work_pool(name)
            logger.info("Work pool %r already exists.", name)
            return
        except ObjectNotFound:
            pass
        try:
            await client.create_work_pool(
                WorkPoolCreate(name=name, type=MANAGED_POOL_TYPE)
            )
            logger.info("Created %s work pool %r.", MANAGED_POOL_TYPE, name)
        except ObjectAlreadyExists:
            logger.info("Work pool %r already exists (created concurrently).", name)


async def _ensure_embedding_limit() -> None:
    """Create or update the limit that all runs in the workspace share.

    One slot is one embedding request. The slots refill at ``embedding_rpm / 60``
    per second.
    """

    rpm = app_config.concurrency.embedding_rpm
    async with get_client() as client:
        await client.upsert_global_concurrency_limit_by_name(
            EMBEDDING_LIMIT, limit=rpm, slot_decay_per_second=rpm / 60
        )
        await _delete_limit(client, LEGACY_EMBEDDING_LIMIT)
    logger.info("Upserted limit %r (%d RPM).", EMBEDDING_LIMIT, rpm)


async def _delete_limit(client: PrefectClient, name: str) -> None:
    try:
        await client.delete_global_concurrency_limit_by_name(name)
        logger.info("Deleted limit %s", name)
    except ObjectNotFound:
        logger.info("Limit %s already absent", name)


def _git_ref(pull_steps: list[dict] | None) -> str:
    for step in pull_steps or []:
        clone = step.get("prefect.deployments.steps.git_clone")
        if clone is None:
            continue
        if clone.get("commit_sha"):
            return f"commit:{clone['commit_sha'][:7]}"
        return f"branch:{clone.get('branch')}"
    return "<no git_clone step>"


async def _status(work_pool: str, groups: tuple[str, ...]) -> None:
    async with get_client() as client:
        try:
            pool = await client.read_work_pool(work_pool)
            click.echo(f"work pool: {pool.name} type={pool.type} status={pool.status}")
        except ObjectNotFound:
            click.echo(f"work pool: {work_pool} <missing — run `up`>")
        try:
            gcl = await client.read_global_concurrency_limit_by_name(EMBEDDING_LIMIT)
            click.echo(
                f"limit: {gcl.name} limit={gcl.limit} "
                f"decay={gcl.slot_decay_per_second}/s active={gcl.active}"
            )
        except ObjectNotFound:
            click.echo(f"limit: {EMBEDDING_LIMIT} <missing — run `up`>")
        for full_name in deployment_full_names(groups):
            try:
                dep = await client.read_deployment_by_name(full_name)
                pool_name = dep.work_pool_name or "<none — clobbered, re-run up>"
                click.echo(
                    f"  {full_name}: work_pool={pool_name} "
                    f"ref={_git_ref(dep.pull_steps)}"
                )
            except ObjectNotFound:
                click.echo(f"  {full_name}: <missing>")
        known = set(deployment_full_names())
        on_pool = await client.read_deployments(
            work_pool_filter=WorkPoolFilter(name=WorkPoolFilterName(any_=[work_pool]))
        )
        for dep in on_pool:
            full_name = f"{(await client.read_flow(dep.flow_id)).name}/{dep.name}"
            if full_name not in known:
                click.echo(
                    f"  {full_name}: ORPHAN — not in the specs; CD never deletes it. "
                    f"Remove it by hand: prefect deployment delete {full_name}"
                )


async def _down(work_pool: str, groups: tuple[str, ...]) -> None:
    async with get_client() as client:
        for full_name in deployment_full_names(groups):
            try:
                dep = await client.read_deployment_by_name(full_name)
                await client.delete_deployment(dep.id)
                logger.info("Deleted deployment %s", full_name)
            except ObjectNotFound:
                logger.info("Deployment %s already absent", full_name)
        if groups:
            logger.info("Kept work pool %s (group-scoped down).", work_pool)
        else:
            try:
                await client.delete_work_pool(work_pool)
                logger.info("Deleted work pool %s", work_pool)
            except ObjectNotFound:
                logger.info("Work pool %s already absent", work_pool)
            await _delete_limit(client, EMBEDDING_LIMIT)
            await _delete_limit(client, LEGACY_EMBEDDING_LIMIT)
    logger.warning(
        "Blocks and variables are kept: delete %s and the tree-* blocks and "
        "variables in the Prefect UI if you no longer need them.",
        PAT_BLOCK_NAME,
    )


def _pool_option(func):
    return click.option("--work-pool", default=MANAGED_WORK_POOL, show_default=True)(
        func
    )


def _parse_groups(ctx, param, value: str) -> tuple[str, ...]:
    """Parse ``--groups`` and reject an unknown group.

    The check runs before a command changes anything, so a typo cannot seed the
    blocks and then deploy nothing.
    """

    groups = tuple(g.strip() for g in value.split(",") if g.strip())
    try:
        deployment_full_names(groups)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc
    return groups


def _groups_option(func):
    return click.option(
        "--groups",
        envvar="GROUPS",
        default="",
        callback=_parse_groups,
        help="Comma-separated pipeline groups (data|memory). Empty = all.",
    )(func)


@click.group()
def cli() -> None:
    """Manage the Prefect Cloud work pool, config, limit and deployments.

    The online and offline pipelines belong to both groups. A command scoped to
    either group covers them, and that includes down.
    """


@cli.command()
@_pool_option
@_groups_option
@click.option("--git-ref", default="main", show_default=True, help="Branch or commit.")
def up(work_pool: str, groups: tuple[str, ...], git_ref: str) -> None:
    """Create the blocks, work pool, limit and deployments (idempotent)."""

    _seed_config_stores()
    asyncio.run(_ensure_work_pool(work_pool))
    asyncio.run(_ensure_embedding_limit())
    ids = deploy_cloud_pipelines(
        work_pool_name=work_pool,
        git_ref=git_ref,
        job_env=managed_env_templates(),
        groups=groups,
    )
    click.echo(f"Deployed {len(ids)} pipeline(s) to {work_pool}.")


@cli.command()
@_pool_option
@_groups_option
@click.option("--git-ref", default="main", show_default=True, help="Branch or commit.")
def update(work_pool: str, groups: tuple[str, ...], git_ref: str) -> None:
    """Apply the deployments again, on an existing work pool and blocks."""

    ids = deploy_cloud_pipelines(
        work_pool_name=work_pool,
        git_ref=git_ref,
        job_env=managed_env_templates(),
        groups=groups,
    )
    click.echo(f"Updated {len(ids)} pipeline(s) on {work_pool}.")


@cli.command()
@_pool_option
@_groups_option
def status(work_pool: str, groups: tuple[str, ...]) -> None:
    """Print the work pool, the limit, the deployments with their git ref, and orphans."""

    asyncio.run(_status(work_pool, groups))


@cli.command()
@_pool_option
@_groups_option
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
def down(work_pool: str, groups: tuple[str, ...], yes: bool) -> None:
    """Delete the deployments, and without --groups also the work pool and limit."""

    scope = f"the {', '.join(groups)} " if groups else "all tree "
    pool_note = (
        ""
        if groups
        else f", the '{work_pool}' work pool and the {EMBEDDING_LIMIT} limit"
    )
    if not yes:
        click.confirm(f"Delete {scope}deployments{pool_note}?", abort=True)
    asyncio.run(_down(work_pool, groups))
    click.echo(f"Tore down {scope}deployments{pool_note}.")


if __name__ == "__main__":
    cli()
