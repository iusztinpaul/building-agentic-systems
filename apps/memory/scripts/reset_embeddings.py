import asyncio
import logging

import click

from tree.cli import user_options
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.sessions import resolve_user_id
from tree.logging import init_logger
from tree.memory.rag.indexing import reset_embeddings

init_logger()
logger = logging.getLogger(__name__)


async def _run(user_id: str | None, user_identifier: str | None, yes: bool) -> None:
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = settings.mongo.mongo_initdb_database
    resolved_user_id = await resolve_user_id(user_id, user_identifier)

    rows = await reset_embeddings(client, database, resolved_user_id, dry_run=not yes)

    if not yes:
        logger.info(
            "Nothing written. Re-run with CONFIRM=yes to reset %d row(s).", rows
        )
        raise SystemExit(1)

    logger.info(
        "Next: make memory-run-indexing-pipeline (then "
        "make memory-run-clustering-pipeline if you use the Embedding map)."
    )


@click.command()
@user_options
@click.option(
    "--yes",
    is_flag=True,
    default=False,
    help="Actually empty the vectors. Without it the command only counts them.",
)
def main(user_id: str | None, user_identifier: str | None, yes: bool) -> None:
    """Empty one user's embeddings, so that the next indexing run computes them again.

    Run this after you change the embedding model, because stored rows do not
    record their model. It works on the active environment, production included.
    Without --yes the command only counts the rows and exits 1.

    Then run make memory-run-indexing-pipeline. It costs embedding tokens, and
    search matches on text only until it finishes. If you use the Embedding map,
    also run make memory-run-clustering-pipeline.
    """

    asyncio.run(_run(user_id, user_identifier, yes))


if __name__ == "__main__":
    main()
