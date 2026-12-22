from types import SimpleNamespace

import pytest
from prefect.client.schemas.objects import State, StateType

from tree.flow_runs import flow_run_status


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (State(type=StateType.SCHEDULED), "scheduled"),
        (State(type=StateType.PENDING), "pending"),
        (None, "unknown"),
        (SimpleNamespace(type=None), "unknown"),
    ],
)
def test_the_status_is_prefects_own_state_name(state: object, expected: str) -> None:
    assert flow_run_status(SimpleNamespace(state=state)) == expected
