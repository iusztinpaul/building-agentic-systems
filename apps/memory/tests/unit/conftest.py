import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tree.config.app_config import EmbeddingConfig, app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.models import modal_cli

TEST_DATABASE = "unit_tests_twin"

MODAL_SDK_RAIL_MESSAGE = (
    "live Modal SDK lookup from a unit test — patch resolve_server_url / use "
    "the modal_seam fixture"
)

MODAL_SDK_RAIL_MARKER = "_tree_modal_sdk_rail"

_MODAL_SDK_DOORS = (
    ("Server", "from_name"),
    ("Function", "from_name"),
    ("App", "lookup"),
    ("Cls", "from_name"),
)


def patch_sleep(mocker, module: str) -> AsyncMock:
    """Stub ``asyncio.sleep`` for ``module`` alone; return the stub.

    ``module`` must use nothing else from ``asyncio``. Never patch
    ``<module>.asyncio.sleep``: that is the shared module, so pymongo's heartbeat
    loop spins on the instant stub, which blocks the event loop and records
    every call until the process runs out of memory.

    Good: ``patch_sleep(mocker, "tree.data.web.web_serp")``.
    Bad: ``mocker.patch("tree.data.web.web_serp.asyncio.sleep", AsyncMock())``.
    """

    sleep = AsyncMock()
    mocker.patch(f"{module}.asyncio", new=SimpleNamespace(sleep=sleep))
    return sleep


def _raise_live_modal_lookup(*_args: object, **_kwargs: object) -> object:
    raise AssertionError(MODAL_SDK_RAIL_MESSAGE)


setattr(_raise_live_modal_lookup, MODAL_SDK_RAIL_MARKER, True)


def _install_modal_sdk_rail(mocker) -> list[str]:
    """Make every live Modal SDK lookup raise and return the names of the patched
    lookups.

    ``modal`` is an optional extra. Without it there is nothing to patch and the list is
    empty. ``Volume``, ``Secret``, ``Dict`` and ``Queue`` stay open because their
    ``from_name`` returns a lazy handle and looks nothing up.
    """

    try:
        import modal
    except ImportError:
        return []

    closed: list[str] = []
    for class_name, attribute in _MODAL_SDK_DOORS:
        door = getattr(modal, class_name, None)
        if door is not None and hasattr(door, attribute):
            mocker.patch.object(door, attribute, new=_raise_live_modal_lookup)
            closed.append(f"modal.{class_name}.{attribute}")
    return closed


def _embedding_double(cfg: EmbeddingConfig) -> str:
    """Name the embedding block that the factory was asked for."""

    if cfg is app_config.models.resolution_embedding:
        return "RESOLUTION-EMBEDDING"
    assert cfg is app_config.models.search_embedding
    return "SEARCH-EMBEDDING"


@pytest.fixture
def modal_seam(mocker) -> SimpleNamespace:
    """Set the provider of each model block and fake the model factories.

    ``modal_backed_models`` calls the factories in the ``get_model`` namespace, so
    patching ``tree.memory.pipeline.get_llm`` does not reach it. The ``providers``
    defaults are the shipped ones. ``llm`` and ``embedding`` are the faked factories,
    which must not be called under a provider other than Modal.
    """

    def _providers(
        *,
        llm: str = "gemini",
        resolution: str = "voyage",
        search: str = "voyage",
    ) -> None:
        for block, provider in (
            ("llm", llm),
            ("resolution_embedding", resolution),
            ("search_embedding", search),
        ):
            mocker.patch(
                f"tree.models.get_model.app_config.models.{block}.provider", provider
            )

    return SimpleNamespace(
        providers=_providers,
        llm=mocker.patch("tree.models.get_model.get_llm", return_value="LLM"),
        embedding=mocker.patch(
            "tree.models.get_model._build_embedding_model",
            side_effect=_embedding_double,
        ),
    )


@pytest.fixture(autouse=True)
def _noop_embedding_rate_limit(mocker) -> None:
    """Stub Prefect's ``rate_limit``, which spends about 3 s per call looking for a
    Prefect server.
    """

    mocker.patch("tree.models.throttle.rate_limit", new_callable=AsyncMock)


@pytest.fixture(autouse=True)
def _modal_dry_run(monkeypatch) -> None:
    """Keep every unit test away from the authenticated ``modal`` CLI.

    A test that forgets to mock ``subprocess.run`` then dry-runs instead of deploying.
    Only the ``run`` fixture lifts this, and it replaces ``subprocess.run`` at the same
    time.
    """

    monkeypatch.setenv(modal_cli.DRY_RUN_ENV, "1")


@pytest.fixture
def modal_sdk_allowed() -> None:
    """Request this fixture to use the real ``modal.Server.from_name`` in one test."""

    return None


@pytest.fixture(autouse=True)
def _no_live_modal_sdk(request, mocker) -> None:
    """Make a live Modal SDK lookup raise in every unit test.

    ``_modal_dry_run`` covers only the CLI. A test that sets a provider to ``modal``
    without patching the model factory would reach Modal through the SDK.
    """

    if "modal_sdk_allowed" in request.fixturenames:
        return

    _install_modal_sdk_rail(mocker)


@pytest.fixture
def run(mocker, monkeypatch):
    """The ``modal`` CLI, faked at ``subprocess.run``.

    The returned spy has a ``state`` that sets what the fake CLI answers:

    * ``endpoints`` and ``apps`` are the rows of the two ``list --json`` commands.
    * ``list_returncode`` and ``list_stdout`` make a list command fail or answer
      something other than a JSON list.
    * ``result`` is what every other command returns.
    * ``results`` is a queue that is used before ``result``, one item per command.
    * ``error`` is raised by every command except the list ones.
    """

    monkeypatch.delenv(modal_cli.DRY_RUN_ENV, raising=False)

    state = SimpleNamespace(
        endpoints=[],
        apps=[],
        list_returncode=0,
        list_stdout=None,
        result=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
        results=[],
        error=None,
    )

    def _fake_modal(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if argv[-2:] == ["list", "--json"]:
            rows = state.endpoints if argv[1] == "endpoint" else state.apps
            stdout = (
                json.dumps(rows) if state.list_stdout is None else state.list_stdout
            )
            return subprocess.CompletedProcess(
                args=argv, returncode=state.list_returncode, stdout=stdout, stderr=""
            )
        if state.error is not None:
            raise state.error
        if state.results:
            return state.results.pop(0)
        return state.result

    spy = mocker.patch.object(modal_cli.subprocess, "run", side_effect=_fake_modal)
    spy.state = state
    return spy


@pytest.fixture(scope="session", autouse=True)
async def _init_beanie():
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(), TEST_DATABASE
    )

    yield

    await client.drop_database(TEST_DATABASE)
    await client.close()
