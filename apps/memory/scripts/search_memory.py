import asyncio
import logging
import textwrap

import click

from tree.cli import user_options
from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.sessions import resolve_user_id
from tree.logging import init_logger
from tree.memory.rag.retrieval import retrieve_parents
from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.types import RetrievalResult, RetrievedParent
from tree.models.get_model import get_embedding_model

init_logger()
logger = logging.getLogger(__name__)

DEGRADED_SEARCH_CAVEAT = (
    "Search ran {mode} — the other search was unavailable; results may miss matches."
)

SEARCH_UNAVAILABLE_LINE = "Search unavailable: {message} — retryable"

_EXCERPT_CHARS = 300


def _format_parent_block(parent: RetrievedParent) -> str:
    title = parent.document.title or parent.document.source_uri or "(untitled)"
    heading = " > ".join(parent.heading_path)
    header = f"[{parent.score:.3f}] {title}"
    if heading:
        header = f"{header} — {heading}"
    excerpt = textwrap.indent(parent.content[:_EXCERPT_CHARS], "    ")
    return f"{header}\n{excerpt}\n    matched children: {len(parent.matched_children)}"


def _print_parents(result: RetrievalResult) -> None:
    """Print the results, after a caveat when only one search leg answered.

    The caveat also comes before "No results.", because an empty answer from one
    leg does not prove that nothing matches.
    """

    if result.search_mode != "hybrid":
        click.echo(DEGRADED_SEARCH_CAVEAT.format(mode=result.search_mode))
    if not result.parents:
        click.echo("No results.")
        return
    for parent in result.parents:
        click.echo(_format_parent_block(parent))
        click.echo("")


async def _run(
    user_id: str | None, user_identifier: str | None, query: str, top_k: int
) -> None:
    """Search the memory of the resolved user.

    There is no **Pre-warm**, because a single query pays for a cold start only
    once.
    """

    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = settings.mongo.mongo_initdb_database
    resolved = await resolve_user_id(user_id, user_identifier)

    logger.info(
        "Retrieving parents for user_id=%s: %r (top_k=%d)", resolved, query, top_k
    )
    try:
        result = await retrieve_parents(
            client, database, query, get_embedding_model(), resolved, top_k=top_k
        )
    except SearchUnavailableError as exc:
        click.echo(SEARCH_UNAVAILABLE_LINE.format(message=exc))
        raise SystemExit(1) from exc
    _print_parents(result)


@click.command()
@user_options
@click.option("--query", "-q", required=True, help="Search query.")
@click.option(
    "--top-k",
    "-k",
    type=click.IntRange(min=1),
    default=app_config.query.top_k,
    show_default=True,
    help="Maximum number of parent chunks to print.",
)
def main(
    user_id: str | None, user_identifier: str | None, query: str, top_k: int
) -> None:
    """Print one user's best-matching parent chunks for a query.

    The results are the same in both memory modes.
    """

    asyncio.run(_run(user_id, user_identifier, query, top_k))


if __name__ == "__main__":
    main()
