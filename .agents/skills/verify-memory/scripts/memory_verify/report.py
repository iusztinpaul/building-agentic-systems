"""Log the run's table (through the logger, never ``print``) and write its JSON."""

import logging
from pathlib import Path

from memory_verify.types import RunReport, Status

logger = logging.getLogger(__name__)

_COLUMNS = (Status.PASS, Status.WARN, Status.FAIL, Status.SKIP)


def render(report: RunReport) -> list[str]:
    """The human summary, one line per entry — kept pure so it is unit-testable."""

    elapsed = (
        f"{(report.finished_at - report.started_at).total_seconds():.0f}s"
        if report.finished_at
        else "?"
    )
    cost = (
        f"${report.metrics.cost_usd:.4f}"
        if report.metrics.cost_usd is not None
        else "n/a"
    )
    if any(line.unpriced for line in report.metrics.cost_lines):
        cost += " + unpriced"
    lines = [
        f"memory-verify  mode={report.mode}  corpus={report.corpus}  "
        f"db={report.database}  commit={report.commit or 'n/a'}  {elapsed}  "
        f"cost {cost}",
        "",
        f"{'module':<15}" + "".join(f"{s.value:>6}" for s in _COLUMNS),
    ]
    for module in report.modules:
        lines.append(
            f"{module.module:<15}" + "".join(f"{module.count(s):>6}" for s in _COLUMNS)
        )
    problems = [
        (module.module, r)
        for module in report.modules
        for r in module.results
        if r.status != Status.PASS
    ]
    if problems:
        lines.append("")
        for module_name, result in problems:
            lines.append(
                f"  {result.status.value.upper():<4} {module_name}: {result.name} — {result.detail}"
            )
    m = report.metrics
    if m.phase_latency_s:
        lines.append("")
        lines.append(
            "phase latency  "
            + "  ".join(f"{k} {v:.0f}s" for k, v in m.phase_latency_s.items())
        )
    if m.online_ingest_s is not None:
        lines.append(f"online ingest  {m.online_ingest_s:.0f}s")
    if m.query_median_ms:
        lines.append(
            "query median   "
            + "  ".join(f"{v:.0f}ms" for v in m.query_median_ms.values())
        )
    if m.cost_lines:
        lines.append(
            "cost by model  "
            + "  ".join(
                f"{c.model} {'unpriced' if c.unpriced else f'${c.usd:.4f}'} "
                f"({c.tokens} tok{', YAML price' if c.yaml_priced else ''})"
                for c in m.cost_lines
            )
        )
    if m.cost_note:
        lines.append(f"cost note      {m.cost_note}")
    lines.append("")
    lines.append("RESULT: " + ("PASS" if report.ok else "FAIL"))
    return lines


def write(report: RunReport, run_dir: Path) -> Path:
    path = run_dir / "report.json"
    path.write_text(report.model_dump_json(indent=2))
    for line in render(report):
        logger.info("%s", line)
    logger.info("report: %s", path)
    return path


def render_checks(report: RunReport) -> list[str]:
    """Every check of every module, one line each — the doctor's whole answer."""

    lines = [
        f"  {result.status.value.upper():<4} {module.module}: {result.name}"
        + (f" — {result.detail}" if result.detail else "")
        for module in report.modules
        for result in module.results
    ]
    return [*lines, "", "RESULT: " + ("PASS" if report.ok else "FAIL")]
