"""Data structures shared by the verifier's runner, modules and report."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

REUSED_STATE = "Reused"


class Status(StrEnum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


class Phase(StrEnum):
    """An ``offline-pipeline`` phase; its value is the phase's flow-run name stem."""

    DATA = "data"
    EXTRACTION = "extraction"
    INDEXING = "indexing"
    CLUSTERING = "clustering"


PHASE_FLOW_NAMES: dict[Phase, str] = {
    Phase.DATA: "data-etl-coordinator",
    Phase.EXTRACTION: "memory-extract-etl-coordinator",
    Phase.INDEXING: "memory-indexing-etl",
    Phase.CLUSTERING: "memory-clustering-etl",
}
"""The child flow each phase runs inside ``offline-pipeline`` (tree/offline.py)."""


class CheckResult(BaseModel):
    name: str
    status: Status
    detail: str = ""


class ModuleReport(BaseModel):
    module: str
    results: list[CheckResult] = Field(default_factory=list)

    def count(self, status: Status) -> int:
        return sum(1 for r in self.results if r.status == status)

    @property
    def failed(self) -> bool:
        return self.count(Status.FAIL) > 0


class PhaseRun(BaseModel):
    """What one phase did in the verifier's offline run."""

    phase: Phase
    state: str | None = Field(
        default=None, description="Final Prefect state name; None if it never ran."
    )
    duration_s: float | None = None
    message: str | None = None

    @property
    def completed(self) -> bool:
        return self.state in {"Completed", REUSED_STATE}


SELF_HOSTED_PROVIDERS = frozenset({"modal"})
"""Providers billed by GPU time, whose spans carry ``total_cost=0`` on purpose."""


class CostLine(BaseModel):
    model: str
    provider: str | None = None
    usd: float = 0.0
    tokens: int = 0
    spans: int = 0
    yaml_priced: bool = Field(
        default=False,
        description="Opik had no price, so the YAML LLM price map priced it.",
    )

    @property
    def unpriced(self) -> bool:
        """A billed model with no cost: Opik and the YAML price maps both lack its price."""

        return self.usd == 0 and self.provider not in SELF_HOSTED_PROVIDERS


class Metrics(BaseModel):
    phase_latency_s: dict[str, float] = Field(default_factory=dict)
    online_ingest_s: float | None = None
    query_median_ms: dict[str, float] = Field(default_factory=dict)
    cost_lines: list[CostLine] = Field(default_factory=list)
    cost_usd: float | None = None
    cost_note: str | None = None


class RunReport(BaseModel):
    mode: str
    corpus: str
    database: str
    commit: str | None = Field(
        default=None,
        description="The working tree the run tested: short SHA, `-dirty` if edited.",
    )
    started_at: datetime
    finished_at: datetime | None = None
    modules: list[ModuleReport] = Field(default_factory=list)
    metrics: Metrics = Field(default_factory=Metrics)

    @property
    def ok(self) -> bool:
        return not any(m.failed for m in self.modules)


class Checks:
    """Collects one module's :class:`CheckResult` rows.

    ``expect`` is the workhorse: a False condition is a ``fail`` (or a ``warn``
    with ``warn=True`` — for LLM-dependent or soft properties).
    """

    def __init__(self) -> None:
        self.results: list[CheckResult] = []

    def add(self, name: str, status: Status, detail: str = "") -> None:
        self.results.append(CheckResult(name=name, status=status, detail=detail))

    def expect(
        self, name: str, condition: bool, detail: str = "", *, warn: bool = False
    ) -> bool:
        if condition:
            self.add(name, Status.PASS, detail)
        else:
            self.add(name, Status.WARN if warn else Status.FAIL, detail)
        return condition

    def skip(self, name: str, reason: str) -> None:
        self.add(name, Status.SKIP, reason)

    @property
    def failed(self) -> bool:
        return any(r.status == Status.FAIL for r in self.results)


class ModuleSpec(BaseModel):
    """A verification silo: which phases it needs and how it checks.

    ``check`` is read-only and runs right after the pipeline. ``mutate`` (optional)
    dispatches or ingests something and runs after every module's ``check``; it is
    skipped under ``REUSE``. ``default`` modules run when ``MODULES`` is unset.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    name: str
    needs: frozenset[Phase] = frozenset()
    default: bool = True
    needs_mcp: bool = False
    check: Callable[[Any, Checks], Awaitable[None]]
    mutate: Callable[[Any, Checks], Awaitable[None]] | None = None


class Scope(BaseModel):
    """The modules, the corpus and the Memory mode a change needs, and why."""

    modules: list[str] = Field(default_factory=list)
    corpus: Literal["light", "full"] = "light"
    memory_mode: Literal["rag", "both"] = "rag"
    reasons: dict[str, list[str]] = Field(default_factory=dict)
