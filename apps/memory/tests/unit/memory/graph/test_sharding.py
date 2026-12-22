from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from prefect.client.schemas.objects import FlowRun, StateType

from tests.prefect_doubles import completed_flow_run, flow_run_in_state
from tree.sharding import _partition_into_shards, _shard_failure_reason


@given(items=st.lists(st.integers(), max_size=60), num_shards=st.integers(1, 12))
def test_partition_is_balanced_and_loses_nothing(
    items: list[int], num_shards: int
) -> None:
    shards = _partition_into_shards(items, num_shards)

    sizes = [len(shard) for shard in shards]
    assert [item for shard in shards for item in shard] == items
    assert len(shards) == min(num_shards, len(items))
    assert sizes == sorted(sizes, reverse=True)
    assert not sizes or sizes[0] - sizes[-1] <= 1


def test_six_items_fill_all_four_shards() -> None:
    assert _partition_into_shards(list("abcdef"), 4) == [
        ["a", "b"],
        ["c", "d"],
        ["e"],
        ["f"],
    ]


def test_completed_flow_run_is_not_a_failure() -> None:
    assert _shard_failure_reason(completed_flow_run()) is None


@pytest.mark.parametrize(
    "state_type", [StateType.FAILED, StateType.CRASHED, StateType.CANCELLED]
)
def test_non_completed_terminal_state_is_a_failure(state_type: StateType) -> None:
    """``run_deployment`` returns these runs instead of raising."""

    reason = _shard_failure_reason(flow_run_in_state(state_type, "worker exploded"))

    assert reason is not None
    assert state_type.value.capitalize() in reason
    assert "worker exploded" in reason


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (RuntimeError("shard blew up"), "shard blew up"),
        (asyncio.CancelledError(), "CancelledError"),
    ],
)
def test_raised_exception_is_a_failure_with_a_readable_reason(
    raised: BaseException, expected: str
) -> None:
    assert _shard_failure_reason(raised) == expected


def test_result_without_a_state_is_a_failure_not_a_silent_success() -> None:
    assert _shard_failure_reason(FlowRun(flow_id=uuid4()))
