"""Drop the MCP SDK's validation dump for request methods the spec does not define.

``mcp.shared.session`` answers an unknown request method with a JSON-RPC error
(the client is told) and ALSO logs the full pydantic error — about 125 lines,
one per ``ClientRequest`` variant — through the ROOT logger
(``logging.warning(f"Failed to validate request: {e}")``), so it cannot be
silenced by logger name. Claude Code sends ``server/discover`` on every
connect, which buried each session's MCP log under that dump.

Only unknown methods are dropped (one DEBUG line remains): a known method with
bad params, e.g. ``tools/call`` without ``name``, keeps its full warning.
"""

import logging
import re
import typing

import mcp.types

logger = logging.getLogger(__name__)

_VALIDATION_FAILURE_PREFIX = "Failed to validate request"
# The first error names the request's method: ``PingRequest.method`` /
# ``Input should be 'ping' [... input_value='server/discover' ...]``.
_METHOD_PATTERN = re.compile(r"input_value='([^']*)'")


def _known_request_methods() -> frozenset[str]:
    """Every ``method`` literal of the SDK's ``ClientRequest`` union."""

    variants = typing.get_args(mcp.types.ClientRequest.model_fields["root"].annotation)
    return frozenset(
        method
        for variant in variants
        for method in typing.get_args(variant.model_fields["method"].annotation)
    )


KNOWN_REQUEST_METHODS = _known_request_methods()


class UnknownRequestMethodFilter(logging.Filter):
    """Reject the SDK's validation warning when its method is not a known one."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if not message.startswith(_VALIDATION_FAILURE_PREFIX):
            return True
        match = _METHOD_PATTERN.search(message)
        if match is None or match.group(1) in KNOWN_REQUEST_METHODS:
            return True
        logger.debug("Rejected MCP request with unknown method %r", match.group(1))
        return False


def install_unknown_request_method_filter() -> None:
    """Attach the filter to the root logger once (idempotent across imports)."""

    root = logging.getLogger()
    if not any(isinstance(f, UnknownRequestMethodFilter) for f in root.filters):
        root.addFilter(UnknownRequestMethodFilter())
