import asyncio
import logging
import webbrowser
from typing import Any

import click
from beanie import PydanticObjectId

from tree.cli import user_options
from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.sessions import resolve_user_id
from tree.logging import init_logger
from tree.memory.clustering.store import load_embedding_map, load_query_map
from tree.memory.rag.retrieval import retrieve_parents
from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.structure import NO_RESULTS_MESSAGE
from tree.memory.visualize.embeddings import (
    NO_EMBEDDINGS_MESSAGE,
    render_embedding_map_file,
    to_embedding_map_payload,
    to_query_map_payload,
    unclustered_warning,
)
from tree.models.get_model import get_embedding_model

init_logger()
logger = logging.getLogger(__name__)


async def _query_payload(
    client: Any, database: str, user_id: PydanticObjectId, query: str, top_k: int
) -> dict[str, Any]:
    """Return the payload for the chunks that match, or exit 1 when none do."""

    try:
        retrieval = await retrieve_parents(
            client, database, query, get_embedding_model(), user_id, top_k=top_k
        )
    except SearchUnavailableError as exc:
        click.echo(f"Search unavailable: {exc} — retryable")
        raise SystemExit(1) from exc
    hit_ids = {
        child.child_id
        for parent in retrieval.parents
        for child in parent.matched_children
    }
    if not hit_ids:
        click.echo(NO_RESULTS_MESSAGE.format(query=query))
        raise SystemExit(1)
    query_map = await load_query_map(client, database, user_id, hit_ids, capped=False)
    payload = to_query_map_payload(query_map, query)
    if not query_map.matched:
        click.echo(payload["warning"] or NO_RESULTS_MESSAGE.format(query=query))
        raise SystemExit(1)
    return payload


async def _run(
    user_id: str | None,
    user_identifier: str | None,
    query: str | None,
    top_k: int,
    hulls: bool,
    output: str | None,
    no_open: bool,
) -> None:
    """Draw the map without the document cap of the MCP tool.

    The warning is printed first, so that an operator who reads one line learns
    that the map is stale.
    """

    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    database = settings.mongo.mongo_initdb_database
    resolved_user_id = await resolve_user_id(user_id, user_identifier)

    if query:
        payload = await _query_payload(client, database, resolved_user_id, query, top_k)
    else:
        embedding_map = await load_embedding_map(
            client, database, resolved_user_id, capped=False
        )
        if embedding_map is None:
            click.echo(NO_EMBEDDINGS_MESSAGE)
            raise SystemExit(1)
        if not embedding_map.points:
            click.echo(unclustered_warning(embedding_map) or NO_EMBEDDINGS_MESSAGE)
            raise SystemExit(1)
        payload = to_embedding_map_payload(embedding_map, hulls=hulls)
    if payload["warning"]:
        click.echo(payload["warning"])

    path = render_embedding_map_file(payload, output)
    if not no_open:
        try:
            webbrowser.open(path.resolve().as_uri())
        except Exception:  # noqa: BLE001
            logger.debug("Could not open a browser for %s", path, exc_info=True)

    click.echo(f"Wrote {path}")
    click.echo(payload["summary"])


@click.command()
@user_options
@click.option(
    "--query",
    "-q",
    default=None,
    help="Draw the chunks matching this query over the rest in grey (no clusters).",
)
@click.option(
    "--top-k",
    "-k",
    type=click.IntRange(min=1),
    default=app_config.query.top_k,
    show_default=True,
    help="Parent chunks to retrieve with --query; their matched children are drawn.",
)
@click.option(
    "--hulls/--no-hulls",
    default=False,
    show_default=True,
    help="Outline each cluster with a convex hull (toggleable in the viewer).",
)
@click.option(
    "--output",
    "-o",
    default=None,
    help=(
        "Output HTML file. Defaults to "
        ".tree/graphs/embedding-map-<UTC-stamp>.html under the repo root."
    ),
)
@click.option(
    "--no-open",
    is_flag=True,
    default=False,
    help="Don't open the browser automatically.",
)
def main(
    user_id: str | None,
    user_identifier: str | None,
    query: str | None,
    top_k: int,
    hulls: bool,
    output: str | None,
    no_open: bool,
) -> None:
    """Render one user's embedding map as an interactive HTML file.

    The map shows the latest run of make memory-run-clustering-pipeline. Chunks
    ingested after that run are left out, and a warning counts them. When there is
    nothing to draw, the command writes no file and exits 1.
    """

    asyncio.run(_run(user_id, user_identifier, query, top_k, hulls, output, no_open))


if __name__ == "__main__":
    main()
