"""The **Request user** seam, patched for every MCP tool test because the ``transport``
of a ``MagicMock`` context is not ``"stdio"`` and the real seam would look for an HTTP
header.
"""

from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId


@pytest.fixture
def request_user_id() -> PydanticObjectId:
    """The id the patched seam resolves to."""

    return PydanticObjectId()


@pytest.fixture(autouse=True)
def _patched_request_user(mocker, request_user_id) -> AsyncMock:
    return mocker.patch(
        "tree.mcp.request_user.resolve_request_user",
        new_callable=AsyncMock,
        return_value=request_user_id,
    )
