import asyncio
import logging
import sys

import click
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import LogFilter, LogFilterFlowRunId
from prefect.utilities.urls import url_for

from tree.cli import warn_ignored_config_overrides
from tree.logging import init_logger

init_logger()
logger = logging.getLogger(__name__)

DEPLOYMENT_NAME = "dream-consolidation-all-users/dream-consolidation-all-users"
POLL_INTERVAL_SECONDS = 2


async def _run() -> None:
    warn_ignored_config_overrides("TREE_DREAM__", "TREE_MODELS__", "TREE_MODAL__")
    async with get_client() as client:
        deployment = await client.read_deployment_by_name(DEPLOYMENT_NAME)

        flow_run = await client.create_flow_run_from_deployment(
            deployment_id=deployment.id,
        )
        logger.info("Flow run created: %s", flow_run.id)
        logger.info("Track at: %s", url_for("flow-run", obj_id=flow_run.id))

        log_filter = LogFilter(flow_run_id=LogFilterFlowRunId(any_=[flow_run.id]))
        log_offset = 0

        while True:
            logs = await client.read_logs(
                log_filter=log_filter, offset=log_offset, limit=100
            )
            for log in logs:
                logger.info(
                    "%s | %s | %s",
                    f"{log.timestamp:%Y-%m-%d %H:%M:%S}",
                    f"{logging.getLevelName(log.level):7s}",
                    log.message,
                )
            log_offset += len(logs)

            run = await client.read_flow_run(flow_run.id)
            if run.state and run.state.is_final():
                if run.state.is_completed():
                    logger.info("Done. Flow completed successfully.")
                else:
                    logger.error("Flow finished with state: %s", run.state.name)
                    sys.exit(1)
                break
            await asyncio.sleep(POLL_INTERVAL_SECONDS)


@click.command()
def main() -> None:
    """Run the dream consolidation for all active users.

    The dream.dry_run key in the YAML config decides whether the run changes the
    graph or only reports. The run does nothing in rag mode.

    Needs the served workflows (make memory-serve-workflows).
    """

    asyncio.run(_run())


if __name__ == "__main__":
    main()
