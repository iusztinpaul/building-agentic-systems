"""Claude Code ``SessionEnd`` hook.

``.claude/settings.json`` sets ``timeout: 60`` because ``SessionEnd`` hooks
otherwise share a budget of 1.5 seconds.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import click

from tree.logging import init_logger
from tree.mcp.hooks import read_hook_input, run

init_logger()
logger = logging.getLogger(__name__)

_FALLBACK_REPO_ROOT = Path(__file__).resolve().parents[3]


def _repo_root(cwd: str) -> Path:
    """Return the directory that holds ``.mcp.json``.

    Claude Code reports the working directory of the session, which can be a
    subdirectory or another checkout.
    """

    if cwd and (Path(cwd) / ".mcp.json").is_file():
        return Path(cwd)
    return _FALLBACK_REPO_ROOT


@click.command()
@click.argument("server_name", default="tree-memory")
def main(server_name: str) -> None:
    """Save the finished Claude Code session to memory over MCP.

    SERVER_NAME is an entry of .mcp.json. The command reads the SessionEnd JSON
    from stdin. It always exits 0, so that a memory failure never blocks the end
    of a session.
    """

    hook_input = read_hook_input(sys.stdin)
    mcp_json = _repo_root(hook_input.cwd) / ".mcp.json"

    sys.exit(asyncio.run(run(hook_input, mcp_json, server_name)))


if __name__ == "__main__":
    main()
