"""Prefect flow-run helpers shared by the data, online and offline modules.

A separate module avoids an import cycle between them.
"""

from typing import Any


class PartialIngestError(RuntimeError):
    """A shard, an item or a phase of a run failed.

    It is raised after every isolated unit ran, so that one failure does not stop
    the others and the flow run still ends as Failed.
    """


def flow_run_status(flow_run: Any) -> str:
    """Return Prefect's own state name in lower case.

    A run that was just created is normally ``scheduled``, or ``pending`` when a
    worker already picked it up. The API can return a fresh run without a state,
    which reads as ``unknown``.
    """

    state = getattr(flow_run, "state", None)
    if state is None or state.type is None:
        return "unknown"
    return str(state.type.value).lower()
