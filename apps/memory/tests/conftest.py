"""``OPIK_TRACK_DISABLE`` is set here, before any test module imports ``opik``, because
the Makefile exports a real ``OPIK_API_KEY`` and a test would otherwise send its traces
to the production project.
"""

import os
from collections.abc import Iterator

import pytest
from hypothesis import settings

settings.register_profile("tree", settings(), deadline=None)
settings.load_profile("tree")

os.environ.setdefault("OPIK_TRACK_DISABLE", "true")


@pytest.fixture(autouse=True, scope="session")
def prefect_temporary_server() -> Iterator[None]:
    """Run every flow the suite triggers against a throwaway Prefect server.

    Without it, each test run leaves about 100 flow runs on the server that
    ``PREFECT_API_URL`` points at.
    """

    from prefect.testing.utilities import prefect_test_harness

    with prefect_test_harness():
        yield
