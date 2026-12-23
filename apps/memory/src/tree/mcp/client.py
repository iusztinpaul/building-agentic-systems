"""Clients for the ``tree-memory`` server deployed on Prefect Horizon."""

from __future__ import annotations

from fastmcp import Client
from fastmcp.server import create_proxy
from fastmcp.server.providers.proxy import FastMCPProxy

from tree.config.settings import settings


def get_cloud_client() -> Client:
    """Build a client that signs in to Horizon with OAuth.

    The first call opens a browser. The user must be a member of the Horizon
    organization. The token is kept in memory, so a new process signs in again.

    A headless caller passes a personal Horizon API key as ``auth`` instead. A
    service-account key carries no email, so its calls answer
    ``configuration_error``.

    The client sends no identity header, because the Horizon gateway adds it. A
    client for a local HTTP server must set ``horizon-actor-email`` itself.
    """

    if not settings.tree_memory_cloud_url:
        raise ValueError(
            "Set TREE_MEMORY_CLOUD_URL to the address of your deployed MCP "
            "server, e.g. https://<your-server-name>.fastmcp.app/mcp."
        )

    return Client(settings.tree_memory_cloud_url, auth="oauth")


def get_cloud_proxy() -> FastMCPProxy:
    """Build a stdio proxy to the cloud ``tree-memory`` server.

    A personal Horizon API key signs the proxy in, so no browser opens. Clients
    that only start stdio servers reach the cloud server through the same
    ``.mcp.json`` entry as the local one.
    """

    api_key = settings.tree_memory_cloud_api_key.get_secret_value()
    if not settings.tree_memory_cloud_url or not api_key:
        raise ValueError(
            "Set TREE_MEMORY_CLOUD_URL and TREE_MEMORY_CLOUD_API_KEY in "
            ".env.prod to reach your deployed MCP server."
        )

    return create_proxy(
        Client(settings.tree_memory_cloud_url, auth=api_key), name="Tree Memory"
    )
