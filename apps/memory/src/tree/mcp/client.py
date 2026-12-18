"""FastMCP client for the cloud-hosted ``tree-memory`` MCP server.

The server is deployed to Prefect Horizon (FastMCP Cloud) and reachable at
``settings.tree_memory_cloud_url`` (``https://<name>.fastmcp.app/mcp``).
Horizon protects it with **Horizon Authentication** (OAuth + organization
membership): clients must be logged into Horizon and a member of the org.
So this helper uses the OAuth flow — ``auth="oauth"`` opens the default
browser on first use, captures the callback, and caches the token for
subsequent calls. A personal Horizon API key also works, as a bearer token
(``Client(url, auth="fmcp_…")`` sends ``Authorization: Bearer fmcp_…``); it
resolves to the same actor email as the OAuth session.

Usage::

    from tree.mcp.client import get_cloud_client

    async with get_cloud_client() as client:
        tools = await client.list_tools()
        result = await client.call_tool("search_memory", {"query": "..."})
"""

from __future__ import annotations

from fastmcp import Client
from fastmcp.server import create_proxy
from fastmcp.server.providers.proxy import FastMCPProxy

from tree.config.settings import settings


def get_cloud_client() -> Client:
    """Build a :class:`fastmcp.Client` for the cloud ``tree-memory`` server.

    Targets ``settings.tree_memory_cloud_url`` and authenticates with the
    Horizon OAuth flow (``auth="oauth"``): the first call opens a browser to
    log into Horizon, then the token is cached for later calls. The returned
    client is an async context manager — open it with ``async with`` before
    calling tools.

    This is the interactive path. A headless caller uses a personal Horizon
    API key instead (``Client(url, auth="fmcp_…")``, a bearer token). A
    service-account key carries no email, so its calls answer
    ``configuration_error``.

    It sends NO identity header: on Horizon the gateway injects the verified
    ``horizon-actor-email`` (and strips any client-supplied ``horizon-*``
    header), and the server resolves the **Request user** from it. A client
    pointed at a LOCAL HTTP server (``make memory-serve-mcp
    TRANSPORT=streamable-http``) has no gateway, so it sets the header itself::

        from fastmcp.client.transports import StreamableHttpTransport

        Client(
            StreamableHttpTransport(
                "http://127.0.0.1:8000/mcp",
                headers={"horizon-actor-email": "<your signed-up identifier>"},
            )
        )

    Raises ``ValueError`` when ``TREE_MEMORY_CLOUD_URL`` is not set: every
    deployment has its own address, so there is no default server.
    """

    if not settings.tree_memory_cloud_url:
        raise ValueError(
            "Set TREE_MEMORY_CLOUD_URL to the address of your deployed MCP "
            "server, e.g. https://<your-server-name>.fastmcp.app/mcp."
        )

    return Client(settings.tree_memory_cloud_url, auth="oauth")


def get_cloud_proxy() -> FastMCPProxy:
    """Build a stdio-servable proxy to the cloud ``tree-memory`` server.

    Signs in with ``settings.tree_memory_cloud_api_key``, a personal Horizon
    API key sent as a bearer token, so no browser opens. It lets a client
    that only spawns stdio servers (Claude Code, Pi, the harness) reach the
    deployed server through the same ``.mcp.json`` entry as the local one.

    Raises ``ValueError`` when the URL or the key is not set.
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
