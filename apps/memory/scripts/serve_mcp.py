"""Entry point for the Tree Memory MCP server.

The server pins no user: each call resolves its **Request user** — over stdio
from ``TREE_USER_IDENTIFIER`` in the process env, over HTTP from the
``horizon-actor-email`` header (``tree.mcp.request_user``, ADR-014).

Usage:
    make memory-serve-mcp
    make memory-serve-mcp TRANSPORT=streamable-http
    uv run python scripts/serve_mcp.py --transport http
    uv run python scripts/serve_mcp.py --cloud   # stdio proxy to the deployed server
"""

from __future__ import annotations

import logging

import click

from tree.logging import init_logger

init_logger()


@click.command()
@click.option(
    "--transport",
    type=click.Choice(["stdio", "http", "sse", "streamable-http"]),
    default=None,
    help="Transport protocol to use. Defaults to FastMCP's stdio.",
)
@click.option(
    "--cloud",
    is_flag=True,
    help="Serve a proxy to the deployed server instead of the local one.",
)
def main(transport: str | None, cloud: bool) -> None:
    """Start the MCP server."""

    if cloud:
        from tree.mcp.client import get_cloud_proxy

        mcp = get_cloud_proxy()
    else:
        from tree.mcp.server import mcp

    logging.getLogger("mcp.server.lowlevel.server").setLevel(logging.WARNING)
    if transport:
        mcp.run(transport=transport, show_banner=False)
    else:
        mcp.run(show_banner=False)


if __name__ == "__main__":
    main()
