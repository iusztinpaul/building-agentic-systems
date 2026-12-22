"""``_fan_out_data``: one worker run per shard, isolated failures, honest accounting."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import StateType

from tests.prefect_doubles import completed_flow_run, flow_run_in_state
from tree.data.offline_pipeline import DataFanOutStats, _fan_out_data

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


def _shards(count: int) -> list[list[dict[str, Any]]]:
    return [[{"type": "web", "uri": f"https://e{i}.example"}] for i in range(count)]


@pytest.mark.parametrize(
    ("trace_headers", "extra"),
    [
        (None, {}),
        ({"opik_trace_id": "t1"}, {"opik_trace_headers": {"opik_trace_id": "t1"}}),
    ],
    ids=["no-trace", "trace-forwarded"],
)
async def test_each_shard_is_dispatched_once_to_the_worker(
    trace_headers: dict[str, str] | None, extra: dict[str, Any]
) -> None:
    shards = _shards(3)
    run_deployment = AsyncMock(return_value=completed_flow_run())

    stats = await _fan_out_data(
        user_id=_USER_ID,
        shards=shards,
        run_deployment=run_deployment,
        opik_trace_headers=trace_headers,
    )

    assert [call.args for call in run_deployment.call_args_list] == [
        ("data-etl-worker/data-etl-worker",)
    ] * 3
    assert [call.kwargs["parameters"] for call in run_deployment.call_args_list] == [
        {"user_id": str(_USER_ID), "sources": shard, **extra} for shard in shards
    ]
    assert stats == DataFanOutStats(shards_total=3, succeeded=3)


async def test_no_shards_dispatches_nothing() -> None:
    run_deployment = AsyncMock()

    stats = await _fan_out_data(
        user_id=_USER_ID, shards=[], run_deployment=run_deployment
    )

    run_deployment.assert_not_called()
    assert stats == DataFanOutStats()


async def test_every_non_completed_run_is_an_isolated_failure() -> None:
    """``run_deployment`` returns a Failed, Crashed or Cancelled run, it does not raise."""

    run_deployment = AsyncMock(
        side_effect=[
            RuntimeError("shard blew up"),
            flow_run_in_state(StateType.FAILED, "worker failed"),
            flow_run_in_state(StateType.CRASHED, "worker crashed"),
            flow_run_in_state(StateType.CANCELLED, "worker cancelled"),
            completed_flow_run(),
        ]
    )

    stats = await _fan_out_data(
        user_id=_USER_ID, shards=_shards(5), run_deployment=run_deployment
    )

    assert (stats.shards_total, stats.succeeded, stats.failed) == (5, 1, 4)
    assert set(stats.failures) == {"0", "1", "2", "3"}
    assert "shard blew up" in stats.failures["0"]
    assert "worker failed" in stats.failures["1"]
    assert "worker crashed" in stats.failures["2"]
    assert "worker cancelled" in stats.failures["3"]


async def test_a_worker_that_failed_only_on_items_counts_as_succeeded() -> None:
    run_deployment = AsyncMock(
        side_effect=[
            completed_flow_run(),
            flow_run_in_state(
                StateType.FAILED,
                "Flow run encountered an exception: PartialIngestError: "
                "items_failed=3; first: ConnectError: dns",
            ),
        ]
    )

    stats = await _fan_out_data(
        user_id=_USER_ID, shards=_shards(2), run_deployment=run_deployment
    )

    assert (stats.succeeded, stats.failed, stats.failures) == (2, 0, {})
    assert stats.items_failed == 3
    assert set(stats.item_failures) == {"1"}
    assert "ConnectError: dns" in stats.item_failures["1"]
