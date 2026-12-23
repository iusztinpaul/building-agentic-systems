"""Dispatch the verifier's pipeline runs and read back what Prefect recorded.

The ``offline-pipeline`` flow isolates per-user phase failures (it logs them and
completes), so its own state says little: the truth is in the CHILD flow runs
each phase starts (``PHASE_FLOW_NAMES``). On the private Prefect server every
flow run belongs to this verify run, so "every run since t0" is exact.
"""

import asyncio
import logging
from datetime import UTC, datetime

from beanie import PydanticObjectId
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import (
    FlowRunFilter,
    FlowRunFilterExpectedStartTime,
)
from pydantic import BaseModel

from memory_verify.types import PHASE_FLOW_NAMES, Phase, PhaseRun
from tree.offline import dispatch_offline_pipeline

logger = logging.getLogger(__name__)

_POLL_S = 5
_RUN_TIMEOUT_S = 3 * 3600


class FlowRunRecord(BaseModel):
    """One flow run on the private server, flattened for checks and reports."""

    id: str
    flow_name: str
    name: str
    state: str | None
    message: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None

    @property
    def duration_s(self) -> float | None:
        if self.start_time and self.end_time:
            return (self.end_time - self.start_time).total_seconds()
        return None


async def wait_for_final(flow_run_id: str, timeout_s: int = _RUN_TIMEOUT_S) -> str:
    """Poll until the run is final; return its state name (never exits the process)."""

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    async with get_client() as client:
        while loop.time() < deadline:
            run = await client.read_flow_run(flow_run_id)
            if run.state and run.state.is_final():
                return run.state.name
            await asyncio.sleep(_POLL_S)
    raise TimeoutError(f"flow run {flow_run_id} not final after {timeout_s}s")


async def run_duration_s(flow_run_id: str) -> float | None:
    """The run's own start→end time as Prefect recorded it (no polling lag)."""

    async with get_client() as client:
        run = await client.read_flow_run(flow_run_id)
    if run.start_time and run.end_time:
        return (run.end_time - run.start_time).total_seconds()
    return None


async def flow_runs_since(since: datetime) -> list[FlowRunRecord]:
    """Every flow run EXPECTED to start at or after ``since``, oldest first.

    Filtering on the expected start (not the actual one) keeps runs that were
    created but never started — stuck Scheduled or Pending — in view.
    """

    async with get_client() as client:
        runs = await client.read_flow_runs(
            flow_run_filter=FlowRunFilter(
                expected_start_time=FlowRunFilterExpectedStartTime(after_=since)
            ),
            limit=200,
        )
        flow_names: dict[str, str] = {}
        records: list[FlowRunRecord] = []
        for run in runs:
            key = str(run.flow_id)
            if key not in flow_names:
                flow_names[key] = (await client.read_flow(run.flow_id)).name
            records.append(
                FlowRunRecord(
                    id=str(run.id),
                    flow_name=flow_names[key],
                    name=run.name,
                    state=run.state.name if run.state else None,
                    message=run.state.message if run.state else None,
                    start_time=run.start_time,
                    end_time=run.end_time,
                )
            )
    return sorted(records, key=lambda r: r.start_time or since)


def phase_runs(
    records: list[FlowRunRecord], phases: set[Phase]
) -> dict[Phase, PhaseRun]:
    """The state of each requested phase, from its child flow run (if any)."""

    out: dict[Phase, PhaseRun] = {}
    for phase in phases:
        matches = [r for r in records if r.flow_name == PHASE_FLOW_NAMES[phase]]
        if not matches:
            out[phase] = PhaseRun(phase=phase, message="no flow run found")
            continue
        failed = [r for r in matches if r.state != "Completed"]
        pick = failed[0] if failed else matches[-1]
        durations = [d for r in matches if (d := r.duration_s) is not None]
        out[phase] = PhaseRun(
            phase=phase,
            state=pick.state,
            duration_s=sum(durations) if durations else None,
            message=pick.message,
        )
    return out


async def run_offline(
    user_id: PydanticObjectId, corpus: str, phases: set[Phase]
) -> tuple[str, datetime, list[FlowRunRecord]]:
    """Dispatch ONE ``offline-pipeline`` run with ``phases`` on; wait; read it back.

    Returns the parent run's final state, the dispatch time and every flow run
    started since (the parent, its phase children and the workers they dispatched).
    """

    since = datetime.now(tz=UTC)
    result = await dispatch_offline_pipeline(
        user_id=user_id,
        source_files=[corpus] if Phase.DATA in phases else None,
        run_data=Phase.DATA in phases,
        run_extraction=Phase.EXTRACTION in phases,
        run_indexing=Phase.INDEXING in phases,
        run_clustering=Phase.CLUSTERING in phases,
    )
    flow_run_id = str(result["flow_run_id"])
    logger.info(
        "Dispatched offline-pipeline %s (phases: %s)",
        flow_run_id,
        ", ".join(sorted(phases)),
    )
    state = await wait_for_final(flow_run_id)
    logger.info("offline-pipeline %s finished: %s", flow_run_id, state)
    return state, since, await flow_runs_since(since)
