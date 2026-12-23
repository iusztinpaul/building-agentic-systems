"""The verification silos, in run order, and which pipeline phases they need."""

from memory_verify.modules import (
    clustering,
    data,
    mcp,
    memory,
    orchestration,
    retrieval,
    storage,
)
from memory_verify.types import ModuleSpec, Phase

MODULES: list[ModuleSpec] = [
    data.SPEC,
    memory.SPEC,
    storage.SPEC,
    retrieval.SPEC,
    mcp.SPEC,
    clustering.SPEC,
    orchestration.SPEC,
]
"""Run order.

``orchestration`` stays last: it reads every flow run, including the ones the
other modules' mutating steps dispatched.
"""
MODULE_NAMES: list[str] = [spec.name for spec in MODULES]


def select_modules(names: list[str] | None) -> list[ModuleSpec]:
    """The modules to run, in run order: ``names``, or every default module.

    Raises:
        ValueError: an unknown module name (lists the valid ones).
    """

    if not names:
        return [spec for spec in MODULES if spec.default]
    unknown = sorted(set(names) - set(MODULE_NAMES))
    if unknown:
        raise ValueError(f"Unknown module(s) {unknown}; valid: {MODULE_NAMES}")
    return [spec for spec in MODULES if spec.name in names]


def needed_phases(modules: list[ModuleSpec]) -> set[Phase]:
    """The union of phases the selected modules need — dispatched once, together."""

    return set().union(*(spec.needs for spec in modules)) if modules else set()
