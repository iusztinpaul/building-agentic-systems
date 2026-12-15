"""
``make memory-verify`` — the end-to-end property verifier (tasks/202).

Glue only: isolates THIS process (its own database + Opik project, applied
before ``tree.config.settings`` loads), then hands off to
:func:`tree.verify.runner.verify`. The memory mode comes from
``TREE_MEMORY__MODE`` (the Makefile sets it per mode) or the YAML default.

Usage:
    make memory-verify
    make memory-verify MODULES=data,storage
    make memory-verify MEMORY_MODE=both
    make memory-verify REUSE=yes MODULES=retrieval
    make memory-verify FROM_DOCUMENTS=yes MODULES=memory
"""

import asyncio
import sys

import click

from tree.config.app_config import app_config
from tree.verify.bootstrap import isolate_process_env

isolate_process_env(app_config.memory.mode)

from tree.logging import init_logger  # noqa: E402

init_logger()

from tree.verify.registry import MODULE_NAMES  # noqa: E402
from tree.verify.runner import verify  # noqa: E402


@click.command()
@click.option(
    "--modules",
    default=None,
    help=f"Comma-separated subset of: {', '.join(MODULE_NAMES)}. "
    "Default: every default module.",
)
@click.option(
    "--reuse", is_flag=True, help="Dispatch nothing; re-check what tree_verify holds."
)
@click.option(
    "--from-documents",
    is_flag=True,
    help="Keep the stored documents and skip the data phase (falls back to "
    "running it when none are stored).",
)
@click.option("--env-target", type=click.Choice(["local", "prod"]), default="local")
def main(
    modules: str | None, reuse: bool, from_documents: bool, env_target: str
) -> None:
    names = [m.strip() for m in modules.split(",") if m.strip()] if modules else None
    report = asyncio.run(
        verify(
            module_names=names,
            reuse=reuse,
            from_documents=from_documents,
            env_target=env_target,
        )
    )
    sys.exit(0 if report.ok else 1)


if __name__ == "__main__":
    main()
