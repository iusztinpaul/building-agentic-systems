"""What a verify run that was killed left behind, and how to remove exactly that.

A run stops its own processes, but a run that is killed outright (``SIGKILL``,
out of memory) cannot. Each run therefore records itself and its children in its
run directory, as pid plus start time, so a later cleanup stops the children of
a dead run and no other process. Good: ``stop_leftovers`` ends pid 9117 because it still has the start
time the dead run recorded. Bad: ``pkill -f prefect``, which also ends the
operator's own serve process.

Scratch state is a run's private ``PREFECT_HOME``. Evidence is the report and
the logs next to it; cleanup never removes them.
"""

import json
import logging
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from pydantic import BaseModel

from memory_verify.runlock import process_alive

logger = logging.getLogger(__name__)

CHILDREN_FILE = "children.json"
SCRATCH_DIR = "prefect-home"
VERIFIER = "verifier"
"""The record name of the run's own process, written first."""

_STOP_TIMEOUT_S = 20


class ChildRecord(BaseModel):
    name: str
    pid: int
    started: str | None


class Leftover(BaseModel):
    run_dir: Path
    child: ChildRecord


def process_started(pid: int) -> str | None:
    """The process's start time as ``ps`` prints it; ``None`` when it is gone.

    A pid is reused after its process ends, the start time with it is not, so
    the pair names one process for good.
    """

    try:
        out = subprocess.run(  # noqa: S603
            ["ps", "-p", str(pid), "-o", "lstart="],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return out.stdout.strip() or None


def read_children(run_dir: Path) -> list[ChildRecord]:
    path = run_dir / CHILDREN_FILE
    if not path.exists():
        return []
    return [ChildRecord.model_validate(row) for row in json.loads(path.read_text())]


def record_child(run_dir: Path, name: str, pid: int) -> None:
    children = [
        *read_children(run_dir),
        ChildRecord(name=name, pid=pid, started=process_started(pid)),
    ]
    (run_dir / CHILDREN_FILE).write_text(
        json.dumps([child.model_dump() for child in children], indent=2)
    )


def remove_scratch(run_dir: Path) -> None:
    """Drop the run's child record and private ``PREFECT_HOME``; keep the rest."""

    (run_dir / CHILDREN_FILE).unlink(missing_ok=True)
    shutil.rmtree(run_dir / SCRATCH_DIR, ignore_errors=True)


def _is_same_process(child: ChildRecord) -> bool:
    return child.started is not None and process_started(child.pid) == child.started


def _run_dirs(root: Path) -> list[Path]:
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def _is_live_run(run_dir: Path) -> bool:
    return any(
        child.name == VERIFIER and _is_same_process(child)
        for child in read_children(run_dir)
    )


def leftover_children(root: Path) -> list[Leftover]:
    """Children still running although the run that started them is gone."""

    return [
        Leftover(run_dir=run_dir, child=child)
        for run_dir in _run_dirs(root)
        if not _is_live_run(run_dir)
        for child in read_children(run_dir)
        if child.name != VERIFIER and _is_same_process(child)
    ]


def stop_leftovers(root: Path) -> list[Leftover]:
    """``SIGTERM`` every leftover child, ``SIGKILL`` what ignores it; return them."""

    leftovers = leftover_children(root)
    for leftover in leftovers:
        os.kill(leftover.child.pid, signal.SIGTERM)
    deadline = time.monotonic() + _STOP_TIMEOUT_S
    while time.monotonic() < deadline and any(
        process_alive(leftover.child.pid) for leftover in leftovers
    ):
        time.sleep(0.5)
    for leftover in leftovers:
        if _is_same_process(leftover.child):
            os.kill(leftover.child.pid, signal.SIGKILL)
        logger.info(
            "Stopped leftover %s (pid %d) of %s",
            leftover.child.name,
            leftover.child.pid,
            leftover.run_dir.name,
        )
    return leftovers


def remove_dead_scratch(root: Path) -> list[Path]:
    """Remove the scratch of every run directory whose processes are all gone."""

    busy = {leftover.run_dir for leftover in leftover_children(root)}
    cleaned: list[Path] = []
    for run_dir in _run_dirs(root):
        has_scratch = (run_dir / SCRATCH_DIR).exists() or (
            run_dir / CHILDREN_FILE
        ).exists()
        if has_scratch and run_dir not in busy and not _is_live_run(run_dir):
            remove_scratch(run_dir)
            cleaned.append(run_dir)
    return cleaned
