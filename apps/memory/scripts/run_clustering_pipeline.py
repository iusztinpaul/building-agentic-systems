import asyncio
import logging

import click

from tree.cli import (
    connect_and_resolve_user,
    user_options,
    wait_for_dispatch,
    warn_ignored_config_overrides,
)
from tree.logging import init_logger
from tree.observability import flush_opik
from tree.offline import dispatch_offline_pipeline

init_logger()
logger = logging.getLogger(__name__)


async def _run(user_id: str | None, user_identifier: str | None) -> None:
    warn_ignored_config_overrides("TREE_MEMORY__CLUSTERING__")
    resolved_user_id = await connect_and_resolve_user(user_id, user_identifier)
    result = await dispatch_offline_pipeline(
        user_id=resolved_user_id,
        run_data=False,
        run_extraction=False,
        run_indexing=False,
        run_clustering=True,
    )
    await wait_for_dispatch(result)
    flush_opik()


@click.command()
@user_options
def main(user_id: str | None, user_identifier: str | None) -> None:
    """Cluster one user's chunks, which gives the Embedding map its data.

    The run skips a user whose latest clustering is still current. It also skips
    a user with fewer chunks than memory.clustering.hdbscan.min_cluster_size.

    Needs the served workflows (make memory-serve-workflows).
    """

    asyncio.run(_run(user_id, user_identifier))


if __name__ == "__main__":
    main()
