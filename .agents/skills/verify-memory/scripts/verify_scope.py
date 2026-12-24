"""
``make memory-verify-scope`` — what ``memory-verify`` must run for a change.

Glue only: reads the changed files (commits since BASE plus uncommitted work), maps them with
:func:`memory_verify.scope.resolve_scope` and logs the result. ``--github-output``
also appends ``modules=<csv>``, ``corpus=<light|full>`` and ``memory_mode=<rag|both>``
to that file, which is how the labeled-PR E2E workflow passes the scope on. An empty ``modules`` means
nothing to verify.

Usage:
    make memory-verify-scope
    make memory-verify-scope BASE=origin/feat/x
"""

import logging
from pathlib import Path

import click

from memory_verify.scope import changed_paths, resolve_scope
from tree.logging import init_logger

init_logger()

logger = logging.getLogger(__name__)


@click.command()
@click.option(
    "--base", default="origin/main", help="Git ref the change is diffed against."
)
@click.option(
    "--github-output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Append `modules`, `corpus` and `memory_mode` to this file ($GITHUB_OUTPUT).",
)
def main(base: str, github_output: Path | None) -> None:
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
    if github_output is not None:
        with github_output.open("a", encoding="utf-8") as out:
            out.write(
                f"modules={csv}\ncorpus={scope.corpus}\nmemory_mode={scope.memory_mode}\n"
            )


if __name__ == "__main__":
    main()
