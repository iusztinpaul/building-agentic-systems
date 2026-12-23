"""``drive.env``: aim any ``make memory-*`` target at the verifier's database.

``make memory-<target> VERIFY=yes`` includes this file, so a manual check reads
and writes the verifier's database as the verifier's user, never the operator's
memory. Good: ``make memory-search QUERY="rdf" VERIFY=yes`` after a run. Bad: the
same command without ``VERIFY=yes``, which searches the operator's memory and
proves nothing about the run.

While a run is held (``HOLD=yes``) the file also carries the private Prefect
server, so a target that dispatches runs the working tree's code there. With no
held stack it carries ``NO_STACK_API_URL`` instead: a dispatch then fails at
once rather than land on the operator's Prefect server, whose worker reads the
operator's database.
"""

import json
from pathlib import Path

from memory_verify.config import verify_config
from tree.config.app_config import app_config
from tree.config.paths import TREE_WORKING_DIR
from tree.mcp.request_user import ACTOR_EMAIL_HEADER

VERIFY_ROOT: Path = TREE_WORKING_DIR / "verify"
"""Every run directory, ``drive.env`` and the held stack's ``.mcp.json``."""

DRIVE_ENV = "drive.env"
HOOK_MCP_JSON = ".mcp.json"
HOOK_SERVER_NAME = "tree-memory"

NO_STACK_API_URL = "http://verify-stack-not-held.invalid/api"


def drive_vars(
    mode: str, *, prefect_api_url: str | None = None, mcp_url: str | None = None
) -> dict[str, str]:
    """The variables a manual check needs; no value may contain a space."""

    cfg = verify_config
    out = {
        "MONGO_INITDB_DATABASE": cfg.database,
        "USER_IDENTIFIER": cfg.user_identifier,
        "TREE_USER_IDENTIFIER": cfg.user_identifier,
        "TREE_MEMORY__MODE": mode,
        "OPIK_PROJECT_NAME": cfg.opik_project,
        "PREFECT_API_URL": prefect_api_url or NO_STACK_API_URL,
    }
    if mcp_url:
        out["MCP_URL"] = mcp_url
    return out


def write_drive_env(
    mode: str, *, prefect_api_url: str | None = None, mcp_url: str | None = None
) -> Path:
    """Write ``drive.env``; with ``mcp_url``, also the hook's ``.mcp.json``.

    The ``.mcp.json`` names the held MCP server under the entry the SessionEnd
    hook looks up, so the hook can be driven against the held stack by passing
    this directory as its ``cwd``.
    """

    VERIFY_ROOT.mkdir(parents=True, exist_ok=True)
    variables = drive_vars(mode, prefect_api_url=prefect_api_url, mcp_url=mcp_url)
    path = VERIFY_ROOT / DRIVE_ENV
    path.write_text("".join(f"{key}={value}\n" for key, value in variables.items()))
    hook_config = VERIFY_ROOT / HOOK_MCP_JSON
    if mcp_url:
        entry = {
            "url": mcp_url,
            "headers": {ACTOR_EMAIL_HEADER: verify_config.user_identifier},
        }
        hook_config.write_text(
            json.dumps({"mcpServers": {HOOK_SERVER_NAME: entry}}, indent=2)
        )
    else:
        hook_config.unlink(missing_ok=True)
    return path


def release_drive_env() -> None:
    """Point ``drive.env`` away from a stack that is gone; keep the rest of it."""

    path = VERIFY_ROOT / DRIVE_ENV
    if not path.exists():
        return
    stored = dict(
        line.split("=", 1) for line in path.read_text().splitlines() if "=" in line
    )
    write_drive_env(stored.get("TREE_MEMORY__MODE", app_config.memory.mode))
