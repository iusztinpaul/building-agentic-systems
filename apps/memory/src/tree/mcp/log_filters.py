"""Log filter for the MCP SDK's dump of requests with an unknown method."""

import logging
import re
import typing

import mcp.types

logger = logging.getLogger(__name__)

_VALIDATION_FAILURE_PREFIX = "Failed to validate request"
_METHOD_PATTERN = re.compile(r"input_value='([^']*)'")


def _known_request_methods() -> frozenset[str]:
    variants = typing.get_args(mcp.types.ClientRequest.model_fields["root"].annotation)
    return frozenset(
        method
        for variant in variants
        for method in typing.get_args(variant.model_fields["method"].annotation)
    )


KNOWN_REQUEST_METHODS = _known_request_methods()


class UnknownRequestMethodFilter(logging.Filter):
    """Reject the SDK's validation warning when the request method is unknown.

    Claude Code sends ``server/discover`` on every connect, and the SDK logs about
    125 lines for it. The SDK uses the root logger, so the logger name cannot
    silence it. A known method with bad parameters keeps its warning.

    The first ``input_value`` in the message is the request's method.
    """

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
    root = logging.getLogger()
    if not any(isinstance(f, UnknownRequestMethodFilter) for f in root.filters):
        root.addFilter(UnknownRequestMethodFilter())
