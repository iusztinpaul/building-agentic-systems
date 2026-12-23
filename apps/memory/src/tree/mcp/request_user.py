"""Resolve the **Request user** of an MCP call.

``tree.mcp.tools`` imports this module, so this module must not import it.
"""

import os

from beanie import PydanticObjectId
from fastmcp import Context
from fastmcp.server.dependencies import get_http_headers

from tree.entities.users import find_user_by_identifier, normalize_identifier

ACTOR_EMAIL_HEADER = "horizon-actor-email"
USER_ENV_VAR = "TREE_USER_IDENTIFIER"

MISSING_HEADER_MESSAGE = (
    "No horizon-actor-email header on this request. On Prefect Horizon the "
    "gateway adds it when Horizon authentication is enabled for this server "
    '(Access mode must not be "Disabled") and the caller is a user with an '
    "email (a service account may have none). Against a local HTTP server "
    "there is no gateway: set the header on your client, e.g. "
    "fastmcp.Client(StreamableHttpTransport(url, headers="
    '{"horizon-actor-email": "<your signed-up identifier>"})).'
)

MISSING_ENV_MESSAGE = (
    "TREE_USER_IDENTIFIER is empty in this stdio server's environment. Set it "
    'in the "env" block of the tree-memory entry (.mcp.json), or in '
    ".env, which that entry loads with --env-file."
)


def unknown_identifier_message(identifier: str) -> str:
    return (
        f"No user with identifier '{identifier}'. Locally, set "
        "TREE_USER_IDENTIFIER in .env to the email you signed up with, which "
        "`make memory-whoami` prints, and restart this server. If you have no "
        "user yet, first run `make memory-signup "
        "USER_IDENTIFIER=your-email@example.com` with your own email. "
        "On Horizon the signed-up identifier must equal your Horizon account "
        "email."
    )


class RequestUserError(Exception):
    """The request carries no usable user. Its message is shown to the user."""


async def resolve_request_user(ctx: Context) -> PydanticObjectId:
    """Resolve the ``User._id`` this request runs as.

    Each transport has one identifier source, and neither falls back to the other.
    The Horizon gateway sets the header after authentication and strips every
    ``horizon-*`` header that a client sends. A client of a local HTTP server sets
    the header itself. So never expose the server without that gateway, or with its
    authentication disabled, because any client could then act as any user.

    ``ctx.transport`` is ``None`` outside a server context. ``get_http_headers``
    returns lowercase names, and an empty dict when there is no HTTP request.
    """

    if ctx.transport == "stdio":
        identifier = os.environ.get(USER_ENV_VAR, "").strip()
        missing_message = MISSING_ENV_MESSAGE
    else:
        identifier = get_http_headers().get(ACTOR_EMAIL_HEADER, "").strip()
        missing_message = MISSING_HEADER_MESSAGE

    if not identifier:
        raise RequestUserError(missing_message)

    identifier = normalize_identifier(identifier)
    user = await find_user_by_identifier(identifier)
    if user is None:
        raise RequestUserError(unknown_identifier_message(identifier))
    return user.id
