import asyncio
import logging

import click
from pymongo import AsyncMongoClient

from tree.config.settings import settings
from tree.db import ModeResetReport, reset_memory_mode
from tree.logging import init_logger

init_logger()
logger = logging.getLogger(__name__)


def _is_prod(env_target: str) -> bool:
    """Return whether the reset would hit production.

    An Atlas URI counts as production for any env target, because direnv exports
    the prod variables into every shell.
    """

    return env_target == "prod" or settings.mongo.mongo_scheme == "mongodb+srv"


def _log_block(report: ModeResetReport) -> None:
    logger.info(
        "Mode reset — env target: %s (%s) · database: %s · "
        "memory.mode (configured): %s · ALL users",
        report.env_target,
        report.target,
        report.database,
        report.configured_mode,
    )
    for name, rows in report.dropped.items():
        logger.info("  %-16s %6d rows  → DROP", f"{name}:", rows)
    for name, rows in report.kept.items():
        suffix = (
            f" ({report.pending_documents} become pending)"
            if name == "documents"
            else ""
        )
        logger.info("  %-16s %6d rows  → kept%s", f"{name}:", rows, suffix)


async def _run(env_target: str, confirm: str | None) -> None:
    """Report the reset, and drop the collections when it is confirmed.

    Prefect's task caches are kept on purpose. Chunks and child embeddings are
    the same in both modes, so the rebuild reuses them at no cost.
    """

    database = settings.mongo.mongo_initdb_database
    client = AsyncMongoClient(settings.mongo.mongo_uri.get_secret_value())
    try:
        report = await reset_memory_mode(
            client, database, env_target=env_target, dry_run=True
        )
        _log_block(report)
        if _is_prod(env_target):
            logger.warning(
                "Target is PROD (%s) — CONFIRM=yes drops the memory of every "
                "user there.",
                report.target,
            )

        if confirm != "yes":
            logger.info(
                "Dry run: nothing dropped. Re-run with CONFIRM=yes to drop "
                "both collections."
            )
            raise SystemExit(1)

        report = await reset_memory_mode(
            client, database, env_target=env_target, dry_run=False
        )
    finally:
        await client.close()

    logger.info(
        "Next: if the workflows started before you set memory.mode, restart them. "
        "Then, run make memory-run-memory-pipeline, once per user — %d "
        "document(s) are pending across all users.",
        report.pending_documents,
    )


@click.command()
@click.option(
    "--env-target",
    type=click.Choice(["local", "prod", "unknown"]),
    default="unknown",
    show_default=True,
    help="The active env target (the Makefile passes it). `unknown` leaves the "
    "prod warning to the Mongo scheme alone.",
)
@click.option(
    "--confirm",
    default=None,
    help="Confirmation token: `yes` drops (on any target). Anything else is a dry run.",
)
def main(env_target: str, confirm: str | None) -> None:
    """Drop the memory of all users, so that it can be rebuilt in another mode.

    Documents and users are kept. The command works on the active environment,
    production included. Without --confirm yes it only prints what it would drop
    and exits 1.

    To switch modes, set memory.mode, run this command, restart
    make memory-serve-workflows, and run make memory-run-memory-pipeline once per
    user. If you set the mode with TREE_MEMORY__MODE, export it in the shell that
    serves the workflows.
    """

    asyncio.run(_run(env_target, confirm))


if __name__ == "__main__":
    main()
