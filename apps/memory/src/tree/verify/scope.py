"""Pick the ``memory-verify`` modules a change needs from the files it touches.

The labeled-PR E2E workflow and ``make memory-verify-scope`` run the same
ordered path rules (``verify.scope`` in ``default.yaml``), so a memory-only
change checks only the memory silo plus what consumes it.
"""

import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

from tree.config.app_config import VerifyScopeRule, app_config
from tree.verify.registry import MODULE_NAMES, MODULES
from tree.verify.types import Scope

REPO_ROOT = Path(__file__).resolve().parents[5]

ALL = "*"


def rule_for(path: str, rules: list[VerifyScopeRule]) -> VerifyScopeRule | None:
    """The first rule with a glob matching ``path``; ``None`` when none does."""

    for rule in rules:
        if any(fnmatchcase(path, pattern) for pattern in rule.paths):
            return rule
    return None


def resolve_scope(
    paths: list[str], rules: list[VerifyScopeRule] | None = None
) -> Scope:
    """Union the modules of every changed file's first matching rule.

    ``*`` expands to every default module. ``orchestration`` joins any
    non-empty scope: it costs no pipeline phase and checks every run the
    others make. Modules come back in run order.

    Raises:
        ValueError: a rule names a module the registry does not know.
    """

    rules = app_config.verify.scope if rules is None else rules
    defaults = [spec.name for spec in MODULES if spec.default]
    wanted: set[str] = set()
    reasons: dict[str, list[str]] = {}
    for path in sorted(set(paths)):
        rule = rule_for(path, rules)
        if rule is None:
            continue
        unknown = set(rule.modules) - set(MODULE_NAMES) - {ALL}
        if unknown:
            raise ValueError(f"verify.scope names unknown module(s) {sorted(unknown)}")
        names = defaults if ALL in rule.modules else rule.modules
        reasons[path] = list(names)
        wanted |= set(names)
    if wanted:
        wanted.add("orchestration")
    return Scope(
        modules=[name for name in MODULE_NAMES if name in wanted], reasons=reasons
    )


def changed_paths(base: str) -> list[str]:
    """Repo-relative paths changed between ``base``'s merge base and ``HEAD``."""

    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def working_tree_id() -> str | None:
    """The tested code: ``HEAD``'s short SHA, ``-dirty`` with uncommitted changes.

    ``None`` outside a git checkout. Good: ``2ceaccc-dirty``. Bad: a report with
    no commit, which nobody can match to a branch later.
    """

    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except OSError, subprocess.CalledProcessError:
        return None
    return f"{sha}-dirty" if dirty else sha
