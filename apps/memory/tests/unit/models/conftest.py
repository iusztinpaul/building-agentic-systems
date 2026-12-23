"""Re-exports the ``hub`` fixture, which lives in ``modal_fixtures`` because a conftest
does not serve the sibling ``scripts`` package.
"""

import httpx
import pytest
from prefect.concurrency.asyncio import ConcurrencySlotAcquisitionError
from prefect.exceptions import PrefectHTTPStatusError

from tests.unit.models.modal_fixtures import hub

__all__ = ["hub", "limiter_401"]


@pytest.fixture
def limiter_401() -> ConcurrencySlotAcquisitionError:
    """The limiter failure that a stale ``PREFECT_API_KEY`` produces.

    Prefect wraps every acquire failure in ``ConcurrencySlotAcquisitionError`` and
    chains the client's ``PrefectHTTPStatusError`` as ``__cause__``.
    """

    request = httpx.Request(
        "POST", "https://api.prefect.cloud/api/accounts/a/workspaces/w/v2/increment"
    )
    response = httpx.Response(
        401,
        request=request,
        json={"detail": "Invalid authentication credentials"},
    )
    cause = PrefectHTTPStatusError.from_httpx_error(
        httpx.HTTPStatusError(
            f"Client error '401 Unauthorized' for url '{request.url}'",
            request=request,
            response=response,
        )
    )
    error = ConcurrencySlotAcquisitionError(
        "Unable to acquire concurrency slots on ['embedding-requests']"
    )
    error.__cause__ = cause
    return error
