"""``orchestration`` — Prefect ran what was asked, and every run finished cleanly.

Runs LAST, so it sees the offline run, any re-index and the MCP-dispatched online
run. On the private server every flow run belongs to this verify run.
"""

import re

from memory_verify.context import VerifyContext
from memory_verify.runs import FlowRunRecord, flow_runs_since
from memory_verify.types import (
    PHASE_FLOW_NAMES,
    REUSED_STATE,
    Checks,
    ModuleSpec,
    Phase,
)

_ATTRIBUTED_TO_DATA = {
    "data-etl-worker",
    "ingest-youtube-batch-etl",
    "ingest-web-url-batch-etl",
}
"""A failed data worker is one source failing to ingest.

The ``data`` module already reports it per source, so here it warns instead of
failing twice.
"""


_OTHER_PHASE_FAILURE = re.compile(
    r"(?:failures: |; )(?:extraction|indexing|clustering) "
)
"""A phase other than data named in ``offline-pipeline``'s PartialIngestError."""


def _attributed_to_data(record: FlowRunRecord) -> bool:
    """A data worker, or an ``offline-pipeline`` whose only failed phase is data."""

    if record.flow_name in _ATTRIBUTED_TO_DATA:
        return True
    message = record.message or ""
    return (
        record.flow_name == "offline-pipeline"
        and "finished with failures: data " in message
        and not _OTHER_PHASE_FAILURE.search(message)
    )


async def check(ctx: VerifyContext, checks: Checks) -> None:
    records = await flow_runs_since(ctx.started_at)
    if ctx.reuse:
        checks.skip("flow runs recorded", "REUSE=yes dispatches nothing")
    else:
        checks.expect("flow runs recorded", bool(records), f"{len(records)} flow runs")
    unfinished = [
        r
        for r in records
        if r.state not in {"Completed", "Failed", "Crashed", "Cancelled"}
    ]
    checks.expect(
        "no run left unfinished",
        not unfinished,
        ", ".join(f"{r.flow_name}={r.state}" for r in unfinished[:5]),
    )
    bad = [r for r in records if r.state in {"Failed", "Crashed", "Cancelled"}]
    hard = [r for r in bad if not _attributed_to_data(r)]
    soft = [r for r in bad if _attributed_to_data(r)]
    checks.expect(
        "no failed runs",
        not hard,
        "; ".join(
            f"{r.flow_name}: {r.state} — {(r.message or '')[:100]}" for r in hard[:3]
        ),
    )
    if soft:
        checks.expect(
            "data workers",
            False,
            "; ".join(f"{r.flow_name}: {(r.message or '')[:100]}" for r in soft[:3]),
            warn=True,
        )
    asked = {
        PHASE_FLOW_NAMES[p]
        for p, run in ctx.phases.items()
        if run.state != REUSED_STATE
    }
    allowed = {PHASE_FLOW_NAMES[p] for p in ctx.phases} | {
        PHASE_FLOW_NAMES[Phase.INDEXING]
    }
    ran = {r.flow_name for r in records} & set(PHASE_FLOW_NAMES.values())
    checks.expect(
        "phases run as requested",
        asked <= ran <= allowed,
        f"asked {sorted(asked)}, ran {sorted(ran)}",
    )
    if ctx.metrics.online_ingest_s is not None:
        online = [r for r in records if r.flow_name == "online-pipeline"]
        checks.expect(
            "online run on the private server",
            any(r.state == "Completed" for r in online),
            f"{len(online)} online-pipeline run(s)",
        )


SPEC = ModuleSpec(name="orchestration", check=check)
