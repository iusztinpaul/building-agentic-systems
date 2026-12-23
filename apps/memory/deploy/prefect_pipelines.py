"""Apply the deployment definitions to Prefect Cloud, for CD and for manual use.

Run ``prefect_pipelines_setup.py up`` once before this script. The deployments
only reference the Prefect blocks and variables, so this script needs
``PREFECT_API_URL`` and ``PREFECT_API_KEY`` but none of the app's secrets.

Optional environment variables:

* ``GIT_REF``: the branch or commit that the runs clone. Defaults to ``main``. CD
  passes the commit that passed CI. After a manual run with the default, the
  runs clone ``main`` until the next CD run pins a commit again.
* ``GROUPS``: ``data``, ``memory`` or both, separated by a comma. Defaults to all.
  The online and offline pipelines belong to both groups.
"""

import logging
import os

from tree.logging import init_logger
from tree.orchestrator import (
    MANAGED_WORK_POOL,
    deploy_cloud_pipelines,
    managed_env_templates,
)

init_logger()
logger = logging.getLogger(__name__)


def main() -> None:
    git_ref = os.environ.get("GIT_REF") or "main"
    groups = tuple(
        g.strip() for g in os.environ.get("GROUPS", "").split(",") if g.strip()
    )
    deployment_ids = deploy_cloud_pipelines(
        work_pool_name=MANAGED_WORK_POOL,
        git_ref=git_ref,
        job_env=managed_env_templates(),
        groups=groups,
    )
    logger.info(
        "Applied %d Prefect deployment(s) on %s @ %s: %s",
        len(deployment_ids),
        MANAGED_WORK_POOL,
        git_ref,
        ", ".join(deployment_ids),
    )


if __name__ == "__main__":
    main()
