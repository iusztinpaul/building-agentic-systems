import asyncio
import logging

import click

from tree.cli import (
    MODE_ONLINE,
    connect_and_resolve_user,
    mode_option,
    user_options,
    wait_for_dispatch,
    warn_ignored_config_overrides,
)
from tree.logging import init_logger
from tree.observability import flush_opik
from tree.offline import dispatch_offline_pipeline

init_logger()
logger = logging.getLogger(__name__)


async def _run(
    user_id: str | None,
    user_identifier: str | None,
    document_ids: list[str] | None,
    source_uris: list[str] | None,
) -> None:
    warn_ignored_config_overrides("TREE_MODELS__", "TREE_MODAL__", "TREE_EXTRACTION__")
    resolved_user_id = await connect_and_resolve_user(user_id, user_identifier)
    result = await dispatch_offline_pipeline(
        user_id=resolved_user_id,
        document_ids=document_ids,
        source_uris=source_uris,
        run_data=False,
    )
    await wait_for_dispatch(result)
    flush_opik()


def _parse_csv(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [entry.strip() for entry in raw.split(",") if entry.strip()] or None


@click.command()
@mode_option
@user_options
@click.option(
    "--doc-ids",
    default=None,
    help=(
        "Comma-separated document ObjectIds to extract. REQUIRED for --mode "
        "online unless --source-uris is given; optional narrowing for --mode "
        "offline (omit → every PENDING document for the resolved user)."
    ),
)
@click.option(
    "--source-uris",
    default=None,
    help=(
        "Comma-separated source_uris to extract — the natural key an ingest "
        "receipt carries (e.g. the canonical YouTube URL, file:///path). "
        "Resolved to this user's document ids by the flow; an unknown URI fails "
        "the run. Satisfies --mode online in place of --doc-ids, and may be "
        "combined with it."
    ),
)
def main(
    mode: str,
    user_id: str | None,
    user_identifier: str | None,
    doc_ids: str | None,
    source_uris: str | None,
) -> None:
    """Build one user's memory from the ingested documents, then index it.

    Offline mode processes every pending document. Online mode processes the
    documents that you select with --doc-ids or --source-uris.

    Needs the served workflows (make memory-serve-workflows).
    """

    if mode == MODE_ONLINE:
        if not doc_ids and not source_uris:
            raise click.UsageError(
                "--mode online requires --doc-ids '<id>[,<id2>]' (the id printed "
                "by run_data_pipeline.py --mode online) or --source-uris "
                "'<uri>[,<uri2>]' (the source_uri an ingest receipt carries)."
            )

    asyncio.run(
        _run(
            user_id,
            user_identifier,
            _parse_csv(doc_ids),
            _parse_csv(source_uris),
        )
    )


if __name__ == "__main__":
    main()
