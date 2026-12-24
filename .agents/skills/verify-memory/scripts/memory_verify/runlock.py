"""One verify run per database.

A run resets ``verify.database`` before it ingests, so a second run on the same
database would drop the first run's rows mid-check. A run therefore holds a lock
document in that database from its reset to its teardown, and a second run is
refused in preflight. Good: two worktrees on one laptop, where the second
``make memory-verify`` fails in a second and names the first. Bad: both running,
each reading the other's half-written rows.

A lock whose process is gone is stale and never blocks: the next run takes it
over. Liveness is only checkable on the same host, so a lock from another host
counts as held.

The same collection records the memory mode and the corpus that the stored rows
were built from, so ``REUSE=yes`` with another one is refused instead of checking
``graphrag`` rows against ``rag`` expectations.
"""

import os
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

LOCK_COLLECTION = "verify_lock"
_LOCK_ID = "run"
_STORED_ID = "stored"


class RunLock(BaseModel):
    host: str
    pid: int
    started_at: datetime
    run_dir: str

    def describe(self) -> str:
        return (
            f"pid {self.pid} on {self.host}, started {self.started_at:%H:%M:%SZ}, "
            f"{self.run_dir}"
        )


def process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def is_stale(lock: RunLock) -> bool:
    """True when the lock's process ran on this host and is gone."""

    return lock.host == socket.gethostname() and not process_alive(lock.pid)


def is_ours(lock: RunLock) -> bool:
    return lock.host == socket.gethostname() and lock.pid == os.getpid()


async def read_lock(db: Any) -> RunLock | None:
    """The stored lock, stale or not; ``None`` when no run holds the database."""

    row = await db[LOCK_COLLECTION].find_one({"_id": _LOCK_ID})
    return RunLock.model_validate(row) if row else None


async def live_holder(db: Any) -> RunLock | None:
    """Another run that holds the database right now; ``None`` when it is free."""

    lock = await read_lock(db)
    if lock is None or is_stale(lock) or is_ours(lock):
        return None
    return lock


async def acquire(db: Any, run_dir: Path) -> RunLock | None:
    """Take the lock for this process.

    Returns ``None`` when taken, else the live run that holds it. A stale lock
    is replaced. The insert is the atomic step: of two runs that start together,
    one gets ``DuplicateKeyError`` and is told about the other.
    """

    lock = await read_lock(db)
    if lock is not None:
        if not is_stale(lock) and not is_ours(lock):
            return lock
        await db[LOCK_COLLECTION].delete_one(
            {"_id": _LOCK_ID, "host": lock.host, "pid": lock.pid}
        )
    mine = RunLock(
        host=socket.gethostname(),
        pid=os.getpid(),
        started_at=datetime.now(tz=UTC),
        run_dir=str(run_dir),
    )
    try:
        await db[LOCK_COLLECTION].insert_one({"_id": _LOCK_ID, **mine.model_dump()})
    except DuplicateKeyError:
        return await read_lock(db)
    return None


async def release(db: Any) -> None:
    """Drop the lock if this process holds it."""

    await db[LOCK_COLLECTION].delete_one(
        {"_id": _LOCK_ID, "host": socket.gethostname(), "pid": os.getpid()}
    )


async def release_stale(db: Any) -> RunLock | None:
    """Drop a lock whose process is gone; return it, or ``None`` when none was."""

    lock = await read_lock(db)
    if lock is None or not is_stale(lock):
        return None
    await db[LOCK_COLLECTION].delete_one(
        {"_id": _LOCK_ID, "host": lock.host, "pid": lock.pid}
    )
    return lock


async def record_stored(db: Any, *, mode: str, corpus: str) -> None:
    """Note the memory mode and the corpus of the rows the run is about to build."""

    await db[LOCK_COLLECTION].replace_one(
        {"_id": _STORED_ID},
        {"_id": _STORED_ID, "mode": mode, "corpus": corpus},
        upsert=True,
    )


async def stored_mode(db: Any) -> str | None:
    """The memory mode the stored rows were built in; ``None`` before any run."""

    row = await db[LOCK_COLLECTION].find_one({"_id": _STORED_ID})
    return row["mode"] if row else None


async def stored_corpus(db: Any) -> str | None:
    """The corpus of the stored documents; ``None`` before any run that notes it."""

    row = await db[LOCK_COLLECTION].find_one({"_id": _STORED_ID})
    return row.get("corpus") if row else None
