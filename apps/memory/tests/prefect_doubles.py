"""``run_deployment`` doubles, kept out of the root conftest because that file must set
``OPIK_TRACK_DISABLE`` before any import that could load ``opik``.
"""

from __future__ import annotations

from uuid import uuid4

from prefect.client.schemas.objects import FlowRun, State, StateType


def flow_run_in_state(state_type: StateType, message: str | None = None) -> FlowRun:
    return FlowRun(flow_id=uuid4(), state=State(type=state_type, message=message))


def completed_flow_run() -> FlowRun:
    return flow_run_in_state(StateType.COMPLETED)
