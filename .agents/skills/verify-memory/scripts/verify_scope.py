"""
``make memory-verify-scope`` — what ``memory-verify`` must run for a change.

Glue only: reads the changed files (commits since BASE plus uncommitted work), maps them with
:func:`memory_verify.scope.resolve_scope` and logs the result.

Usage:
    make memory-verify-scope
    make memory-verify-scope BASE=origin/feat/x
"""

import logging

import click

from memory_verify.scope import changed_paths, resolve_scope
from tree.logging import init_logger

init_logger()

logger = logging.getLogger(__name__)


@click.command()
@click.option(
    "--base", default="origin/main", help="Git ref the change is diffed against."
)
def main(base: str) -> None:
    paths = changed_paths(base)
    scope = resolve_scope(paths)
    for path in paths:
        modules = scope.reasons.get(path)
        logger.info("%s -> %s", path, ",".join(modules) if modules else "(none)")
    csv = ",".join(scope.modules)
    logger.info(
        "Scope vs %s: %s",
        base,
        f"MODULES={csv} CORPUS={scope.corpus} MEMORY_MODE={scope.memory_mode}"
        if csv
        else "nothing to verify",
    )


if __name__ == "__main__":
    main()
