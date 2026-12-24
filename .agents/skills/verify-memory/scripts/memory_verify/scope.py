"""Pick the ``memory-verify`` modules, corpus and Memory mode a change needs.

The labeled-PR E2E workflow and ``make memory-verify-scope`` run the same
ordered path rules (``scope`` in the skill's ``config.yaml``), so a memory-only
change checks only the memory silo plus what consumes it.
"""

import subprocess
from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

from memory_verify.config import REPO_ROOT, VerifyScopeRule, verify_config
from memory_verify.registry import MODULE_NAMES, MODULES
from memory_verify.types import Scope

ALL = "*"


def rule_for(path: str, rules: list[VerifyScopeRule]) -> VerifyScopeRule | None:
    """The first rule with a glob matching ``path``; ``None`` when none does."""

    for rule in rules:
        if any(fnmatchcase(path, pattern) for pattern in rule.paths):
            return rule
    return None


def _any_match(paths: Iterable[str], patterns: list[str]) -> bool:
    return any(fnmatchcase(path, pattern) for path in paths for pattern in patterns)


def resolve_scope(
    paths: list[str], rules: list[VerifyScopeRule] | None = None
) -> Scope:
    """Union the modules of every changed file's first matching rule.

    ``*`` expands to every default module. ``orchestration`` joins any
    non-empty scope: it costs no pipeline phase and checks every run the
    others make. Modules come back in run order. A file that matches
    ``graphrag_paths`` turns the Memory mode from ``rag`` into ``both``, and one
    that matches ``full_corpus_paths`` turns the corpus from ``light`` into
    ``full``.

    Raises:
        ValueError: a rule names a module the registry does not know.
    """

    rules = verify_config.scope if rules is None else rules
    defaults = [spec.name for spec in MODULES if spec.default]
    wanted: set[str] = set()
    reasons: dict[str, list[str]] = {}
    for path in sorted(set(paths)):
        rule = rule_for(path, rules)
        if rule is None:
            continue
        unknown = set(rule.modules) - set(MODULE_NAMES) - {ALL}
        if unknown:
            raise ValueError(
                f"config.yaml scope names unknown module(s) {sorted(unknown)}"
            )
        names = defaults if ALL in rule.modules else rule.modules
        reasons[path] = list(names)
        wanted |= set(names)
    if wanted:
        wanted.add("orchestration")
    touches_graphrag = _any_match(reasons, verify_config.graphrag_paths)
    needs_full = _any_match(reasons, verify_config.full_corpus_paths)
    return Scope(
        modules=[name for name in MODULE_NAMES if name in wanted],
        corpus="full" if needs_full else "light",
        memory_mode="both" if touches_graphrag else "rag",
        reasons=reasons,
    )


def _git_lines(args: list[str], repo_root: Path) -> list[str]:
    out = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line.strip()]


def changed_paths(base: str, repo_root: Path = REPO_ROOT) -> list[str]:
    """Repo-relative paths that differ from ``base``'s merge base with ``HEAD``.

    Counts commits, staged and unstaged edits and untracked files, because a
    change is verified before it is committed. Good: an uncommitted edit to
    ``retrieval/`` scopes ``retrieval``. Bad: ``nothing to verify`` for a
    working tree full of edits.
    """

    merge_base = _git_lines(["merge-base", base, "HEAD"], repo_root)[0]
    tracked = _git_lines(["diff", "--name-only", merge_base], repo_root)
    untracked = _git_lines(["ls-files", "--others", "--exclude-standard"], repo_root)
    return sorted({*tracked, *untracked})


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
