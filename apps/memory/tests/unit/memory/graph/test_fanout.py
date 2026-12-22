"""Document-shard fan-out, driven through a fake ``run_deployment``."""

from __future__ import annotations

from typing import Any

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import FlowRun, StateType

from tests.prefect_doubles import completed_flow_run, flow_run_in_state
from tree.memory.graph.sharding import _fan_out_extraction

_SHARDS = [["a", "b"], ["c"], ["d"]]


class _FakeRunDeployment:
    """Records every dispatch and settles each shard with its scripted outcome."""

    def __init__(self, outcomes: dict[str, FlowRun | Exception] | None = None) -> None:
        self._outcomes = outcomes or {}
        self.names: list[str] = []
        self.parameters: list[dict[str, Any]] = []

    async def __call__(self, name: str, parameters: dict[str, Any]) -> FlowRun:
        self.names.append(name)
        self.parameters.append(parameters)
        outcome = self._outcomes.get(parameters["document_ids"][0])
        if isinstance(outcome, Exception):
            raise outcome
        return outcome or completed_flow_run()


@pytest.mark.parametrize("headers", [None, {"opik_trace_id": "t1"}])
async def test_each_shard_is_dispatched_once_to_the_worker(
    headers: dict[str, str] | None,
) -> None:
    """Prefect rejects unknown parameters, so the payload must match exactly."""

    user_id = PydanticObjectId()
    runner = _FakeRunDeployment()

    stats = await _fan_out_extraction(
        user_id=user_id,
        shards=_SHARDS,
        run_deployment=runner,
        opik_trace_headers=headers,
    )

    extra = {"opik_trace_headers": headers} if headers else {}
    assert runner.parameters == [
        {"user_id": str(user_id), "document_ids": shard, **extra} for shard in _SHARDS
    ]
    assert all("worker" in name for name in runner.names)
    assert (stats.shards_total, stats.succeeded, stats.failed) == (3, 3, 0)
    assert stats.failures == {}


@pytest.mark.parametrize(
    "outcome",
    [
        RuntimeError("shard blew up"),
        flow_run_in_state(StateType.FAILED, "shard blew up"),
    ],
    ids=["raised", "returned-failed-run"],
)
async def test_one_failing_shard_is_recorded_and_isolated(
    outcome: FlowRun | Exception,
) -> None:
    runner = _FakeRunDeployment({"c": outcome})

    stats = await _fan_out_extraction(
        user_id=PydanticObjectId(), shards=_SHARDS, run_deployment=runner
    )

    assert len(runner.parameters) == 3
    assert (stats.shards_total, stats.succeeded, stats.failed) == (3, 2, 1)
    assert list(stats.failures) == ["1"]
    assert "shard blew up" in stats.failures["1"]


async def test_no_shards_dispatches_nothing() -> None:
    runner = _FakeRunDeployment()

    stats = await _fan_out_extraction(
        user_id=PydanticObjectId(), shards=[], run_deployment=runner
    )

    assert runner.parameters == []
    assert (stats.shards_total, stats.succeeded, stats.failed) == (0, 0, 0)
