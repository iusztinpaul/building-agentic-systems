"""One verify run: preflight → reset → stack → ONE offline run → checks → report.

The verifier tests the code in the working tree against the pinned corpus, in
isolation (``tree.verify.bootstrap`` + ``tree.verify.stack``), and always tears
its processes down, whatever fails.
"""

import logging
import traceback
from datetime import UTC, datetime
from pathlib import Path

from prefect.settings import PREFECT_API_URL, temporary_settings

from tree.config.app_config import app_config
from tree.config.paths import TREE_WORKING_DIR
from tree.config.settings import settings
from tree.config.sources import load_sources
from tree.db import MODE_BOUND_COLLECTIONS, init_mongodb
from tree.entities.documents import Document, SourceType
from tree.entities.users import User, find_user_by_identifier, normalize_identifier
from tree.verify.bootstrap import isolation_env
from tree.verify.context import VerifyContext
from tree.verify.metrics import gate_metrics, read_cost
from tree.verify.modules.preflight import run_preflight
from tree.verify.registry import needed_phases, select_modules
from tree.verify.report import write
from tree.verify.runs import phase_runs, run_offline
from tree.verify.stack import Stack, child_env
from tree.verify.types import (
    REUSED_STATE,
    CheckResult,
    Checks,
    ModuleReport,
    ModuleSpec,
    Phase,
    PhaseRun,
    RunReport,
    Status,
)

logger = logging.getLogger(__name__)

_CLUSTERING_ENV = {"TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE": "5"}
"""Small corpus: HDBSCAN's default min_cluster_size (15) would skip it entirely."""


async def _reset(client: object, *, keep_documents: bool) -> None:
    """Start from a known state — ONLY inside the verifier's own database."""

    database = app_config.verify.database
    assert settings.mongo.mongo_initdb_database == database
    db = client[database]  # type: ignore[index]
    doomed = list(MODE_BOUND_COLLECTIONS)
    if not keep_documents:
        doomed += ["documents", "graph_files", "sessions"]
    for name in doomed:
        await db.drop_collection(name)
    logger.info("Reset %s: dropped %s", database, ", ".join(doomed))


async def _ensure_user() -> User:
    identifier = app_config.verify.user_identifier
    user = await find_user_by_identifier(identifier)
    if user is None:
        user = User(identifier=normalize_identifier(identifier))
        await user.insert()
    else:
        await user.ensure_self_person()
    return user


def _skip_reason(spec: ModuleSpec, ctx: VerifyContext) -> str | None:
    missing = [p.value for p in sorted(spec.needs) if not ctx.phase_completed(p)]
    if not missing:
        return None
    states = ", ".join(
        f"{p}={(ctx.phases.get(Phase(p)) or PhaseRun(phase=Phase(p))).state}"
        for p in missing
    )
    return f"needed phase(s) did not complete: {states}"


async def _run_step(
    spec: ModuleSpec, step: str, ctx: VerifyContext, report: ModuleReport
) -> None:
    checks = Checks()
    fn = spec.check if step == "check" else spec.mutate
    assert fn is not None
    try:
        await fn(ctx, checks)
    except Exception as exc:  # noqa: BLE001
        logger.error("%s %s crashed:\n%s", spec.name, step, traceback.format_exc())
        checks.add(f"{step} crashed", Status.FAIL, f"{type(exc).__name__}: {exc}")
    report.results.extend(checks.results)


async def verify(
    *,
    module_names: list[str] | None,
    reuse: bool,
    from_documents: bool,
    env_target: str,
) -> RunReport:
    cfg = app_config.verify
    mode = app_config.memory.mode
    started = datetime.now(tz=UTC)
    run_dir: Path = TREE_WORKING_DIR / "verify" / f"{started:%Y%m%dT%H%M%SZ}-{mode}"
    run_dir.mkdir(parents=True, exist_ok=True)
    report = RunReport(
        mode=mode, corpus=cfg.corpus, database=cfg.database, started_at=started
    )

    modules = select_modules(module_names)
    corpus = load_sources([cfg.corpus])
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(), cfg.database
    )

    pre = Checks()
    await run_preflight(pre, client, env_target=env_target, corpus=corpus)
    report.modules.append(ModuleReport(module="preflight", results=pre.results))
    if pre.failed:
        report.finished_at = datetime.now(tz=UTC)
        write(report, run_dir)
        return report

    if not reuse:
        await _reset(client, keep_documents=from_documents)
    user = await _ensure_user()
    assert user.id is not None
    ctx = VerifyContext(
        mode=mode,
        client=client,
        database=cfg.database,
        user_id=user.id,
        corpus=corpus,
        run_dir=run_dir,
        started_at=started,
        reuse=reuse,
        from_documents=from_documents,
    )
    phases = needed_phases(modules)
    reused: set[Phase] = set()
    if from_documents and Phase.DATA in phases:
        stored = await Document.find(
            {"user_id": user.id, "source_type": {"$ne": SourceType.LATENT}}
        ).count()
        if stored:
            reused.add(Phase.DATA)
            logger.info("FROM_DOCUMENTS: reusing %d stored documents", stored)
        else:
            logger.warning("FROM_DOCUMENTS: no stored documents; running data")
    stack = Stack(run_dir, child_env(isolation_env(mode)))
    try:
        api_url = await stack.start_prefect()
        with temporary_settings(updates={PREFECT_API_URL: api_url}):
            await stack.start_serve(
                _CLUSTERING_ENV if Phase.CLUSTERING in phases else None
            )
            if any(spec.needs_mcp for spec in modules):
                ctx.mcp_url = await stack.start_mcp()

            if reuse:
                reused = set(phases)
            ctx.phases = {p: PhaseRun(phase=p, state=REUSED_STATE) for p in reused}
            to_run = phases - reused
            if to_run:
                _state, _since, records = await run_offline(
                    ctx.user_id, cfg.corpus, to_run
                )
                ctx.phases |= phase_runs(records, to_run)
            ctx.metrics.phase_latency_s = {
                p.value: run.duration_s
                for p, run in sorted(ctx.phases.items())
                if run.duration_s is not None
            }

            reports = {spec.name: ModuleReport(module=spec.name) for spec in modules}
            last = [s for s in modules if s.name == "orchestration"]
            first = [s for s in modules if s.name != "orchestration"]
            skipped: set[str] = set()
            for spec in first:
                reason = _skip_reason(spec, ctx)
                if reason:
                    reports[spec.name].results.append(
                        CheckResult(name="skipped", status=Status.SKIP, detail=reason)
                    )
                    skipped.add(spec.name)
                    continue
                await _run_step(spec, "check", ctx, reports[spec.name])
            if not reuse:
                for spec in first:
                    if spec.mutate is not None and spec.name not in skipped:
                        await _run_step(spec, "mutate", ctx, reports[spec.name])
            for spec in last:
                await _run_step(spec, "check", ctx, reports[spec.name])
            report.modules.extend(reports[spec.name] for spec in modules)
    except Exception as exc:  # noqa: BLE001
        logger.error("verify stack crashed:\n%s", traceback.format_exc())
        report.modules.append(
            ModuleReport(
                module="stack",
                results=[
                    CheckResult(
                        name="stack crashed",
                        status=Status.FAIL,
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                ],
            )
        )
    finally:
        stack.stop()

    await read_cost(ctx.metrics, started)
    gates = Checks()
    gate_metrics(ctx.metrics, gates)
    report.modules.append(ModuleReport(module="metrics", results=gates.results))
    report.metrics = ctx.metrics
    report.finished_at = datetime.now(tz=UTC)
    write(report, run_dir)
    return report
