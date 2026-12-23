"""The **Graph download** that delivers every visualization.

Pages are stored in MongoDB and not on the server's disk, because on Horizon
another instance can answer the read. There is no inline MCP App view, because
large views failed through Horizon.

``graph_file`` raises only ``ResourceError``, because FastMCP can mask the
message of any other exception. It gives the same message for an unknown file,
an expired file and another user's file, so a guesser learns nothing. It sets
the MIME type on the content because FastMCP 3.2 serves the ``bytes`` of a
resource template as ``application/octet-stream``.

``tree.mcp.tools`` imports this module, so the functions here import it
locally.
"""

import gzip
import logging
import re
import secrets
import webbrowser
from typing import Any

from beanie import PydanticObjectId
from fastmcp import Context
from fastmcp.exceptions import ResourceError
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.tools import ToolResult
from mcp import types
from pymongo.errors import PyMongoError

from tree.config.app_config import app_config
from tree.entities.graph_files import GraphFile
from tree.mcp import request_user
from tree.mcp.server import mcp
from tree.memory.visualize.graph import (
    _payload_noun,
    _render_graph_file,
    render_graph_html,
)

logger = logging.getLogger(__name__)

_ORDER_ADJECTIVE = {"recency": "most-recent", "relevance": "most-relevant"}

GZIP_MIME = "application/gzip"

DOWNLOAD_CONTRACT = (
    "Read the linked `graphs://…html.gz` resource — an `application/gzip` blob: "
    "write its base64 `blob` to a file and run "
    "`base64 -d < blob.b64 | gunzip > <name>.html` "
    "(Python: `gzip.decompress(base64.b64decode(blob))`), "
    "then open the `.html` in a browser."
)


_GRAPH_FILE_NAME = re.compile(r"[A-Za-z0-9_-]{22}\.html\.gz")


def _ttl_minutes() -> int:
    return max(1, app_config.mcp.graph_file_ttl_seconds // 60)


def _minutes(n: int) -> str:
    return f"{n} minute" if n == 1 else f"{n} minutes"


async def _graph_tool_result(
    ctx: Context,
    payload: dict[str, Any],
    summary: str,
    *,
    user_id: PydanticObjectId,
    query: str = "",
) -> ToolResult | str:
    """Store the rendered payload and answer with a link to it.

    The answer never carries the payload, so it stays small for any view.
    ``summary`` is kept verbatim, because ``query_memory`` and ``search_memory``
    put their results in it. A failed write answers the **Tool error envelope** as
    a ``str``.

    On ``stdio`` the server's disk is the user's disk, so the page is also saved
    there and opened in a browser.

    FastMCP reads a docstring at import, so the tool docstrings hold copies of
    ``DOWNLOAD_CONTRACT``. Change them together. ``graph_file`` accepts only names
    with the 22 characters that ``token_urlsafe(16)`` returns.
    """

    noun = _payload_noun(payload)

    html = render_graph_html(payload)
    name = secrets.token_urlsafe(16) + ".html.gz"
    try:
        await GraphFile(
            user_id=user_id,
            name=name,
            html_gz=gzip.compress(html.encode("utf-8")),
        ).insert()
    except PyMongoError as exc:
        from tree.mcp.tools import storage_error

        return storage_error("graph file write", exc)

    link = types.ResourceLink(
        type="resource_link",
        uri=f"graphs://{name}",  # type: ignore[arg-type]
        name=name,
        mimeType=GZIP_MIME,
        description=(
            f"gzip-compressed self-contained interactive {noun} — "
            "base64-decode the blob, gunzip, open the .html"
        ),
    )
    ttl = _minutes(_ttl_minutes())

    if ctx.transport == "stdio":
        path = _render_graph_file(payload, query=query)
        opened = False
        try:
            opened = webbrowser.open(path.resolve().as_uri())
        except Exception:  # noqa: BLE001
            opened = False
        closing = (
            "Opened it in your browser."
            if opened
            else (
                "Open it in a browser to explore (drag nodes, zoom/pan). "
                f"{DOWNLOAD_CONTRACT}"
            )
        )
        text = (
            f"{summary}. I saved a self-contained interactive {noun} to:\n"
            f"{path}\n{closing} The graphs:// link expires in about {ttl}."
        )
    else:
        text = (
            f"{summary}. I rendered a self-contained interactive {noun} as a "
            f"download. {DOWNLOAD_CONTRACT} The link expires in about {ttl}."
        )

    return ToolResult(content=[types.TextContent(type="text", text=text), link])


@mcp.resource("graphs://{name}", mime_type=GZIP_MIME)
async def graph_file(name: str, ctx: Context) -> ResourceResult:
    """Gzip of a rendered graph visualization — the **Graph download**.

    Serves the **Graph file** a visualize tool stored in MongoDB, as an MCP
    BLOB (base64 in the frame), to the user who rendered it — any server
    instance can answer. Only the ``<token>.html.gz`` names the tools hand out
    are served, and only until the link expires (a few minutes). Read the
    linked `graphs://…html.gz` resource — an `application/gzip` blob: write its
    base64 `blob` to a file and run `base64 -d < blob.b64 | gunzip > <name>.html`
    (Python: `gzip.decompress(base64.b64decode(blob))`), then open the `.html`
    in a browser.
    """

    if not _GRAPH_FILE_NAME.fullmatch(name):
        raise ResourceError(
            f"Invalid graph file name: {name!r} (expected <name>.html.gz)"
        )
    try:
        user_id = await request_user.resolve_request_user(ctx)
        row = await GraphFile.find_one(
            GraphFile.name == name, GraphFile.user_id == user_id
        )
    except request_user.RequestUserError as exc:
        raise ResourceError(str(exc)) from exc
    except PyMongoError as exc:
        from tree.mcp.tools import STORAGE_UNAVAILABLE_MESSAGE

        logger.exception("graphs://%s read failed: memory store unreachable", name)
        raise ResourceError(STORAGE_UNAVAILABLE_MESSAGE) from exc
    if row is None:
        raise ResourceError(
            f"Graph file '{name}' not found or expired (download links expire "
            f"after about {_minutes(_ttl_minutes())}) — run the visualize tool "
            "again."
        )
    return ResourceResult([ResourceContent(row.html_gz, mime_type=GZIP_MIME)])
