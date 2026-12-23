"""Process isolation for the verifier — applied BEFORE ``tree.config.settings`` loads.

``settings`` is an import-time singleton that also reads ``.env``, and ``make``'s
``include .env`` + ``export`` puts the operator's ``MONGO_INITDB_DATABASE`` into
the environment. So the verifier overrides the isolation variables in
``os.environ`` first, from the skill's ``config.yaml``, and refuses to run if
``settings`` was already imported (it would hold the operator's database).
"""

import os
import sys

from memory_verify.config import verify_config

NEVER_CRON = "0 0 31 2 *"
"""Never fires: Feb 31. Keeps the dream cron (graphrag) from starting mid-run."""


def isolation_env(mode: str) -> dict[str, str]:
    """The env every verifier process gets: its DB, mode, Opik project, no crons."""

    cfg = verify_config
    return {
        "MONGO_INITDB_DATABASE": cfg.database,
        "OPIK_PROJECT_NAME": cfg.opik_project,
        "TREE_MEMORY__MODE": mode,
        "TREE_PREFECT__OFFLINE_CRON_ACTIVE": "false",
        "TREE_DREAM__CRON": NEVER_CRON,
    }


def isolate_process_env(mode: str) -> None:
    """Apply :func:`isolation_env` to THIS process; call before importing settings.

    Raises:
        RuntimeError: ``tree.config.settings`` is already imported, so its
            database setting can no longer be changed.
    """

    if "tree.config.settings" in sys.modules:
        raise RuntimeError(
            "tree.config.settings was imported before isolate_process_env(); the "
            "verifier would run against the operator's database. Call it first."
        )
    os.environ.update(isolation_env(mode))
