import asyncio
import logging
import sys
from typing import Any

import click

from tree.cli import (
    MODE_ONLINE,
    build_online_source,
    connect_and_resolve_user,
    mode_option,
    user_options,
    wait_for_dispatch,
    warn_ignored_config_overrides,
)
from tree.config.sources import build_uri_sources, parse_uri_token
from tree.logging import init_logger
from tree.observability import flush_opik
from tree.offline import dispatch_offline_pipeline
from tree.online import dispatch_online_pipeline

init_logger()
logger = logging.getLogger(__name__)


async def _run_offline(
    user_id: str | None,
    user_identifier: str | None,
    source_files: list[str],
    inline_sources: list[dict[str, Any]],
) -> None:
    warn_ignored_config_overrides("TREE_MODELS__", "TREE_MODAL__", "TREE_EXTRACTION__")
    resolved_user_id = await connect_and_resolve_user(user_id, user_identifier)
    result = await dispatch_offline_pipeline(
        user_id=resolved_user_id,
        source_files=source_files or None,
        sources=inline_sources or None,
    )
    await wait_for_dispatch(result)
    flush_opik()


async def _run_online(
    user_id: str | None,
    user_identifier: str | None,
    source: str,
    title: str | None,
) -> None:
    warn_ignored_config_overrides("TREE_MODELS__", "TREE_MODAL__")
    resolved_user_id = await connect_and_resolve_user(user_id, user_identifier)
    online_source = build_online_source(source, title)
    try:
        result = await dispatch_online_pipeline(
            online_source, resolved_user_id, run_extraction=True
        )
    except ValueError as exc:
        logger.error("Invalid source: %s", exc)
        sys.exit(1)
    await wait_for_dispatch(result)
    flush_opik()


@click.command()
@mode_option
@user_options
@click.option(
    "--source-file",
    "source_files",
    multiple=True,
    help=(
        "[offline] Repeatable. A committed source file to ingest (e.g. "
        "``sources/backfill.yaml``). Combine freely with ``--uri``; pass neither "
        "to ingest the default backfill+listen set."
    ),
)
@click.option(
    "--uri",
    "uris",
    multiple=True,
    help=(
        "[offline] Repeatable. An ad-hoc source URL, optionally suffixed ``=TYPE`` "
        "(e.g. ``https://blog.com/feed=substack_rss``); inferred otherwise. "
        "``huggingface_dataset`` is rejected — define those in a YAML file."
    ),
)
@click.option(
    "--source",
    default=None,
    help="[online] The ONE source to ingest: http(s) URL or local file path.",
)
@click.option(
    "--title",
    default=None,
    help="[online] Optional title override (local files only).",
)
def main(
    mode: str,
    user_id: str | None,
    user_identifier: str | None,
    source_files: tuple[str, ...],
    uris: tuple[str, ...],
    source: str | None,
    title: str | None,
) -> None:
    """Ingest sources, build one user's memory from them, and index it.

    Offline mode ingests the selected source files and URLs. Online mode ingests
    one source, and stops there when that source is already stored.

    Needs the served workflows (make memory-serve-workflows).
    """

    if mode == MODE_ONLINE:
        if not source:
            raise click.UsageError("--mode online requires --source '<url|path>'.")
        if source_files or uris:
            raise click.UsageError("--source-file/--uri are offline-only selectors.")
        asyncio.run(_run_online(user_id, user_identifier, source, title))
        return

    if source or title:
        raise click.UsageError("--source/--title are online-only (pass --mode online).")
    specs = [parse_uri_token(token) for token in uris]
    inline_sources = [s.model_dump() for s in build_uri_sources(specs)]
    asyncio.run(
        _run_offline(user_id, user_identifier, list(source_files), inline_sources)
    )


if __name__ == "__main__":
    main()
