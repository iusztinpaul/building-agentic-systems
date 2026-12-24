"""One verify run: preflight → lock → reset → stack → ONE offline run → checks → report.

The verifier tests the code in the working tree against a pinned corpus, in
isolation (``memory_verify.bootstrap`` + ``memory_verify.stack``), and always tears
its processes down, whatever fails — ``SIGTERM`` included.

``doctor`` answers "can a run start here?" without starting one, and ``cleanup``
removes what a killed run left behind.
"""

import asyncio
import logging
import os
import signal
import traceback
from datetime import UTC, datetime
from pathlib import Path

from prefect.settings import PREFECT_API_URL, temporary_settings

from memory_verify import runlock
from memory_verify.bootstrap import isolation_env
from memory_verify.config import verify_config
from memory_verify.context import VerifyContext
from memory_verify.drive import VERIFY_ROOT, release_drive_env, write_drive_env
from memory_verify.leftovers import remove_dead_scratch, stop_leftovers
from memory_verify.metrics import gate_metrics, read_cost
from memory_verify.modules.preflight import run_preflight
from memory_verify.registry import needed_phases, select_modules
from memory_verify.report import render_checks, write
from memory_verify.runs import phase_runs, run_offline
from memory_verify.scope import working_tree_id
from memory_verify.stack import Stack, child_env
from memory_verify.types import (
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
from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.config.sources import SourceEntry, load_sources
from tree.db import MODE_BOUND_COLLECTIONS, init_mongodb
from tree.entities.documents import Document, SourceType
from tree.entities.users import User, find_user_by_identifier, normalize_identifier

logger = logging.getLogger(__name__)

_CLUSTERING_ENV = {"TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE": "5"}
"""Small corpus: HDBSCAN's default min_cluster_size (15) would skip it entirely."""


async def _reset(client: object, *, keep_documents: bool) -> None:
    """Start from a known state — ONLY inside the verifier's own database."""

    database = verify_config.database
    assert settings.mongo.mongo_initdb_database == database
    db = client[database]  # type: ignore[index]
    doomed = list(MODE_BOUND_COLLECTIONS)
    if not keep_documents:
        doomed += ["documents", "graph_files", "sessions"]
    for name in doomed:
        await db.drop_collection(name)
    logger.info("Reset %s: dropped %s", database, ", ".join(doomed))


async def _ensure_user() -> User:
    identifier = verify_config.user_identifier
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


async def _preflight(
    env_target: str, corpus_name: str
) -> tuple[Checks, object, list[SourceEntry]]:
    cfg = verify_config
    corpus = load_sources([cfg.corpora[corpus_name].path])
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(), cfg.database
    )
    checks = Checks()
    await run_preflight(checks, client, env_target=env_target, corpus=corpus)
    return checks, client, corpus


def _new_report(corpus_name: str) -> RunReport:
    cfg = verify_config
    return RunReport(
        mode=app_config.memory.mode,
        corpus=corpus_name,
        database=cfg.database,
        commit=working_tree_id(),
        started_at=datetime.now(tz=UTC),
    )


async def doctor(*, env_target: str, corpus_name: str) -> RunReport:
    """Run the preflight alone and log every check: starts nothing, resets nothing.

    Adds what the verifier's database holds, so a ``REUSE=yes`` or ``VERIFY=yes``
    check knows whether there is anything to read.
    """

    report = _new_report(corpus_name)
    checks, client, _corpus = await _preflight(env_target, corpus_name)
    if not checks.failed:
        db = client[report.database]  # type: ignore[index]
        documents = await db["documents"].count_documents({})
        rows = await db["memory"].count_documents({})
        stored = await runlock.stored_mode(db)
        stored_corpus = await runlock.stored_corpus(db)
        usable = bool(documents and rows and stored)
        checks.add(
            "stored data",
            Status.PASS if usable else Status.SKIP,
            f"{documents} documents, {rows} memory rows in {report.database}, "
            f"built in {stored or 'no'} mode from the {stored_corpus or 'unknown'} corpus"
            + ("" if usable else " — run make memory-verify first"),
        )
    report.modules.append(ModuleReport(module="preflight", results=checks.results))
    report.finished_at = datetime.now(tz=UTC)
    logger.info(
        "memory-verify doctor  mode=%s  db=%s  commit=%s",
        report.mode,
        report.database,
        report.commit or "n/a",
    )
    for line in render_checks(report):
        logger.info("%s", line)
    return report


async def cleanup(*, env_target: str) -> None:
    """Remove what a killed run left: its processes, lock, scratch and stack address.

    Touches nothing of a run that is still alive, and never a report or a log.
    The lock lives in MongoDB, so on a prod target it is left alone.
    """

    stopped = stop_leftovers(VERIFY_ROOT)
    holder = None
    if env_target != "prod" and settings.mongo.mongo_scheme != "mongodb+srv":
        client = await init_mongodb(
            settings.mongo.mongo_uri.get_secret_value(), verify_config.database
        )
        db = client[verify_config.database]
        stale = await runlock.release_stale(db)
        if stale is not None:
            logger.info("Released the stale lock of %s", stale.describe())
        holder = await runlock.live_holder(db)
    if holder is None:
        release_drive_env()
    else:
        logger.info("A run is alive and was left alone: %s", holder.describe())
    cleaned = remove_dead_scratch(VERIFY_ROOT)
    logger.info(
        "Cleanup: stopped %d leftover process(es), removed the scratch of %d run(s); "
        "reports and logs kept under %s",
        len(stopped),
        len(cleaned),
        VERIFY_ROOT,
    )


async def _hold(ctx: VerifyContext, api_url: str, *, checks_ok: bool) -> None:
    """Keep the stack up for manual checks until this process is signalled."""

    write_drive_env(ctx.mode, prefect_api_url=api_url, mcp_url=ctx.mcp_url)
    logger.info(
        "HOLD: checks %s; the stack is up for `make memory-<target> VERIFY=yes` "
        "(Prefect %s, MCP %s). Run directory: %s. Stop it with: kill %d",
        "passed" if checks_ok else "FAILED",
        api_url,
        ctx.mcp_url,
        ctx.run_dir,
        os.getpid(),
    )
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if task is not None:
            task.uncancel()
        logger.info("HOLD: released")


async def verify(
    *,
    corpus_name: str,
    module_names: list[str] | None,
    reuse: bool,
    from_documents: bool,
    hold: bool,
    env_target: str,
) -> RunReport:
    cfg = verify_config
    mode = app_config.memory.mode
    report = _new_report(corpus_name)
    started = report.started_at
    run_dir: Path = VERIFY_ROOT / f"{started:%Y%m%dT%H%M%SZ}-{mode}"
    run_dir.mkdir(parents=True, exist_ok=True)

    modules = select_modules(module_names)
    pre, client, corpus = await _preflight(env_target, corpus_name)
    db = client[cfg.database]  # type: ignore[index]
    if reuse and not pre.failed:
        stored = await runlock.stored_mode(db)
        pre.expect(
            "stored mode",
            stored == mode,
            f"{cfg.database} holds {stored} rows: REUSE=yes needs MEMORY_MODE={stored}"
            if stored
            else f"{cfg.database} holds no run: run make memory-verify without REUSE",
        )
    if (reuse or from_documents) and not pre.failed:
        stored_corpus = await runlock.stored_corpus(db)
        pre.expect(
            "stored corpus",
            stored_corpus in (None, corpus_name),
            f"{cfg.database} holds the {stored_corpus or 'unknown'} corpus, "
            f"asked for {corpus_name}: pass CORPUS={stored_corpus}, or drop REUSE "
            "and FROM_DOCUMENTS to ingest again",
        )
    if not pre.failed:
        holder = await runlock.acquire(db, run_dir)
        if holder is not None:
            pre.expect("lock taken", False, f"lost the race to {holder.describe()}")
    report.modules.append(ModuleReport(module="preflight", results=pre.results))
    if pre.failed:
        report.finished_at = datetime.now(tz=UTC)
        write(report, run_dir)
        return report

    task = asyncio.current_task()
    assert task is not None
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        ctx = await _run(
            report, modules, client, corpus, run_dir, reuse, from_documents, hold
        )
    finally:
        await runlock.release(db)
        write_drive_env(mode)

    await read_cost(ctx.metrics, started)
    gates = Checks()
    gate_metrics(ctx.metrics, gates, cfg.corpora[corpus_name].cost_ceiling_usd)
    report.modules.append(ModuleReport(module="metrics", results=gates.results))
    report.metrics = ctx.metrics
    report.finished_at = report.finished_at or datetime.now(tz=UTC)
    write(report, run_dir)
    return report


async def _run(
    report: RunReport,
    modules: list[ModuleSpec],
    client: object,
    corpus: list[SourceEntry],
    run_dir: Path,
    reuse: bool,
    from_documents: bool,
    hold: bool,
) -> VerifyContext:
    """Reset, start the stack, run the phases and the checks, stop the stack."""

    cfg = verify_config
    mode = report.mode
    if not reuse:
        await _reset(client, keep_documents=from_documents)
        await runlock.record_stored(
            client[cfg.database],  # type: ignore[index]
            mode=mode,
            corpus=report.corpus,
        )
    user = await _ensure_user()
    assert user.id is not None
    ctx = VerifyContext(
        mode=mode,
        client=client,
        database=cfg.database,
        user_id=user.id,
        corpus=corpus,
        run_dir=run_dir,
        started_at=report.started_at,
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
            if hold or any(spec.needs_mcp for spec in modules):
                ctx.mcp_url = await stack.start_mcp()

            if reuse:
                reused = set(phases)
            ctx.phases = {p: PhaseRun(phase=p, state=REUSED_STATE) for p in reused}
            to_run = phases - reused
            if to_run:
                _state, _since, records = await run_offline(
                    ctx.user_id, cfg.corpora[report.corpus].path, to_run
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
            if hold:
                report.finished_at = datetime.now(tz=UTC)
                await _hold(ctx, api_url, checks_ok=report.ok)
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
    return ctx
