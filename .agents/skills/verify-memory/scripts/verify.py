"""
``make memory-verify`` — the end-to-end property verifier.

Glue only: isolates THIS process (its own database + Opik project, applied
before ``tree.config.settings`` loads), then hands off to
:func:`memory_verify.runner.verify`. The memory mode comes from
``TREE_MEMORY__MODE`` (the Makefile sets it per mode) or the YAML default.

Usage:
    make memory-verify
    make memory-verify CORPUS=full
    make memory-verify MODULES=data,storage
    make memory-verify MEMORY_MODE=both
    make memory-verify REUSE=yes MODULES=retrieval
    make memory-verify FROM_DOCUMENTS=yes MODULES=memory
    make memory-verify HOLD=yes REUSE=yes
    make memory-verify-doctor
    make memory-verify-cleanup
"""

import asyncio
import sys

import click

from memory_verify.bootstrap import isolate_process_env
from tree.config.app_config import app_config

isolate_process_env(app_config.memory.mode)

from tree.logging import init_logger  # noqa: E402

init_logger()

from memory_verify.config import verify_config  # noqa: E402
from memory_verify.registry import MODULE_NAMES  # noqa: E402
from memory_verify.runner import cleanup, doctor, verify  # noqa: E402


@click.command()
@click.option(
    "--corpus",
    type=click.Choice(list(verify_config.corpora)),
    default="light",
    help="The pinned sources to ingest. `full` covers every source type and costs more.",
)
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
@click.option(
    "--hold",
    is_flag=True,
    help="After the checks, keep the stack up for manual checks until killed.",
)
@click.option(
    "--doctor",
    "run_doctor",
    is_flag=True,
    help="Run the preflight alone: can a run start here? Starts nothing.",
)
@click.option(
    "--cleanup",
    "run_cleanup",
    is_flag=True,
    help="Remove what a killed run left; keeps reports and logs.",
)
@click.option("--env-target", type=click.Choice(["local", "prod"]), default="local")
def main(
    corpus: str,
    modules: str | None,
    reuse: bool,
    from_documents: bool,
    hold: bool,
    run_doctor: bool,
    run_cleanup: bool,
    env_target: str,
) -> None:
    if run_cleanup:
        asyncio.run(cleanup(env_target=env_target))
        return
    if run_doctor:
        sys.exit(
            0
            if asyncio.run(doctor(env_target=env_target, corpus_name=corpus)).ok
            else 1
        )
    names = [m.strip() for m in modules.split(",") if m.strip()] if modules else None
    report = asyncio.run(
        verify(
            corpus_name=corpus,
            module_names=names,
            reuse=reuse,
            from_documents=from_documents,
            hold=hold,
            env_target=env_target,
        )
    )
    sys.exit(0 if report.ok else 1)


if __name__ == "__main__":
    main()
