"""Unit tests for ``tree.mcp.log_filters``: the MCP SDK's validation dump for an
unknown request method is dropped; every other record passes untouched."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from pydantic import ValidationError

import mcp.types
from tree.mcp.log_filters import (
    KNOWN_REQUEST_METHODS,
    UnknownRequestMethodFilter,
    install_unknown_request_method_filter,
)


def _sdk_validation_message(method: str, params: dict[str, object]) -> str:
    """The exact text ``mcp.shared.session`` logs for a request it cannot parse."""

    with pytest.raises(ValidationError) as excinfo:
        mcp.types.ClientRequest.model_validate({"method": method, "params": params})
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


def test_known_methods_cover_the_spec_requests() -> None:
    assert {"initialize", "ping", "tools/list", "tools/call"} <= KNOWN_REQUEST_METHODS
    assert "server/discover" not in KNOWN_REQUEST_METHODS


@pytest.mark.usefixtures("root_filter")
def test_drops_the_dump_for_an_unknown_method(
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = _sdk_validation_message("server/discover", {})

    with caplog.at_level(logging.WARNING):
        logging.warning(message)

    assert caplog.records == []


@pytest.mark.usefixtures("root_filter")
def test_keeps_the_warning_for_a_known_method_with_bad_params(
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = _sdk_validation_message("tools/call", {})

    with caplog.at_level(logging.WARNING):
        logging.warning(message)

    assert [r.getMessage() for r in caplog.records] == [message]


@pytest.mark.usefixtures("root_filter")
def test_passes_unrelated_root_warnings(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        logging.warning("Vector search index is stale")

    assert [r.getMessage() for r in caplog.records] == ["Vector search index is stale"]


def test_install_is_idempotent(root_filter: None) -> None:
    install_unknown_request_method_filter()

    root_filters = [
        f
        for f in logging.getLogger().filters
        if isinstance(f, UnknownRequestMethodFilter)
    ]
    assert len(root_filters) == 1
