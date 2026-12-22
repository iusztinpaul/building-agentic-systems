"""Only the MCP SDK's validation dump for an UNKNOWN request method is dropped."""

import logging
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

import mcp.types
from tree.mcp.log_filters import (
    UnknownRequestMethodFilter,
    install_unknown_request_method_filter,
)


def _sdk_validation_message(method: str) -> str:
    """The exact text ``mcp.shared.session`` logs for a request it cannot parse."""

    with pytest.raises(ValidationError) as excinfo:
        mcp.types.ClientRequest.model_validate({"method": method, "params": {}})
    return f"Failed to validate request: {excinfo.value}"


@pytest.fixture
def root_filter() -> Iterator[None]:
    """Install the filter on the root logger and remove it afterwards."""

    install_unknown_request_method_filter()
    yield
    root = logging.getLogger()
    for existing in [
        f for f in root.filters if isinstance(f, UnknownRequestMethodFilter)
    ]:
        root.removeFilter(existing)


@pytest.mark.usefixtures("root_filter")
def test_drops_the_dump_for_an_unknown_method(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        logging.warning(_sdk_validation_message("server/discover"))

    assert caplog.records == []


@pytest.mark.usefixtures("root_filter")
def test_keeps_bad_params_of_a_known_method_and_unrelated_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    messages = [_sdk_validation_message("tools/call"), "Vector search index is stale"]

    with caplog.at_level(logging.WARNING):
        for message in messages:
            logging.warning(message)

    assert [r.getMessage() for r in caplog.records] == messages
