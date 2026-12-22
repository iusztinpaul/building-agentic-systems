"""The Modal test doubles more than one test module needs (PR #44, Nit 3).

Imported into ``tests/unit/models/conftest.py`` — which is how the fixtures
below reach every module in this package — and imported DIRECTLY by
``tests/unit/scripts/test_modal_model_script.py``, because a conftest only
serves its own directory tree and that module lives in a sibling one. Same
mechanism as ``tests/prefect_doubles.py``, already imported by four modules.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
from openai import AsyncOpenAI
from pytest_mock import MockerFixture

from tree.config.app_config import (
    ModalEmbeddingModelConfig,
    ModalLLMModelConfig,
    app_config,
)
from tree.models import modal_router


def endpoint_row(name: str, status: str = "live") -> dict[str, str]:
    """A ``modal endpoint list --json`` row (modal 1.5.5 columns).

    ``live`` and ``provisioning`` are the two statuses the live run saw
    (2026-09-21); the id is fake, as every id here is.
    """

    return {
        "name": name,
        "endpoint_id": "ep-FAKE0000000000000000",
        "status": status,
        "created_at": "2026-08-24T10:00:00Z",
        "created_by": "someone",
    }


def app_row(description: str, state: str = "deployed") -> dict[str, str]:
    """A ``modal app list --json`` row (modal 1.5.5 columns)."""

    return {
        "app_id": "ap-abcdefghijklmnopqrstuv",
        "description": description,
        "state": state,
        "tasks": "0",
        "created_at": "2026-09-20T10:00:00Z",
        "stopped_at": "",
    }


@pytest.fixture
def hub(mocker) -> SimpleNamespace:
    """The Hugging Face API, faked at the transport.

    Returns a namespace with ``cards`` (repo id -> the JSON to answer),
    ``status`` (repo id -> an HTTP status to answer instead), ``requests``
    (every request made) and ``error`` (an exception the transport raises).
    The default answer is a card with no ``base_model``, which is the
    voyage-4-nano case (no lineage -> the App).

    The router reads a model's fine-tune lineage whenever Modal answers "not in
    the catalog", so a test that drives the router un-mocked reaches
    huggingface.co — which is why the driver's module requests this for EVERY
    test (an autouse wrapper there), while the router's own tests take it by
    name.
    """

    state = SimpleNamespace(cards={}, status={}, requests=[], error=None, body=None)

    def _handler(request: httpx.Request) -> httpx.Response:
        state.requests.append(request)
        if state.error is not None:
            raise state.error
        repo_id = str(request.url).split("/api/models/")[-1]
        if repo_id in state.status:
            return httpx.Response(state.status[repo_id], json={"error": "nope"})
        if state.body is not None:
            return httpx.Response(200, content=state.body)
        return httpx.Response(200, json=state.cards.get(repo_id, {"cardData": {}}))

    transport = httpx.MockTransport(_handler)

    def _client(**kwargs: Any) -> httpx.Client:
        return httpx.Client(transport=transport, **kwargs)

    # The SHIM replaces the httpx reference the router holds, never
    # `httpx.Client` itself: openai subclasses that class at import time, and a
    # patched-out class breaks every later import in the session.
    mocker.patch.object(
        modal_router,
        "httpx",
        SimpleNamespace(Client=_client, HTTPStatusError=httpx.HTTPStatusError),
    )
    return state


def patch_server(
    mocker, module: ModuleType, *, url: str, served_model: str
) -> SimpleNamespace:
    """Patch the three coroutines a Modal client's warm body awaits.

    Patched on the CLIENT's bindings (``module`` is ``modal_embedding`` or
    ``modal_llm``), so the real modules — and the ``modal`` SDK
    ``modal_server`` imports — are never exercised.
    """

    return SimpleNamespace(
        resolve=mocker.patch.object(
            module,
            "resolve_server_url",
            new_callable=mocker.AsyncMock,
            return_value=url,
        ),
        poll=mocker.patch.object(
            module,
            "poll_health",
            new_callable=mocker.AsyncMock,
            return_value=1.5,
        ),
        served=mocker.patch.object(
            module,
            "served_model_id",
            new_callable=mocker.AsyncMock,
            return_value=served_model,
        ),
    )


EMBEDDING = ModalEmbeddingModelConfig(
    repo_id="acme/embed",
    native_dimensions=4,
    matryoshka_dimensions=[2, 4],
    query_prompt="Query: ",
    document_prompt="Doc: ",
)
PLAIN_EMBEDDING = ModalEmbeddingModelConfig(
    repo_id="acme/plain-embed", native_dimensions=3
)
LLM = ModalLLMModelConfig(repo_id="acme/llm")
THINKING_LLM = ModalLLMModelConfig(
    repo_id="acme/thinking-llm",
    max_tokens=64,
    chat_template_kwargs={"enable_thinking": False},
)


def install_catalog(mocker: MockerFixture) -> None:
    """Replace the shipped **Modal catalog** with the four entries above."""

    mocker.patch.object(
        app_config.modal, "embedding_models", [EMBEDDING, PLAIN_EMBEDDING]
    )
    mocker.patch.object(app_config.modal, "llm_models", [LLM, THINKING_LLM])


class WireStub:
    """An OpenAI-compatible server the REAL ``AsyncOpenAI`` talks to.

    Only the SDK's transport is replaced, so its timeout, its retry budget and
    the body it builds are the production ones. ``failures`` are served one per
    request before ``respond`` takes over: a status to fail with, or an
    exception the transport raises.
    """

    def __init__(self, respond: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self.respond = respond
        self.requests: list[httpx.Request] = []
        self.failures: list[int | Exception] = []
        self.clients: list[AsyncOpenAI] = []

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure, json={"error": {"message": "nope"}})
        return httpx.Response(200, json=self.respond(json.loads(request.content)))

    def build(self, **kwargs: Any) -> AsyncOpenAI:
        transport = httpx.MockTransport(self._handle)
        client = AsyncOpenAI(
            **kwargs, http_client=httpx.AsyncClient(transport=transport)
        )
        self.clients.append(client)
        return client

    @property
    def bodies(self) -> list[dict[str, Any]]:
        """The JSON body of every request, as the server would parse it."""

        return [json.loads(request.content) for request in self.requests]


def patch_wire(
    mocker: MockerFixture,
    module: ModuleType,
    respond: Callable[[dict[str, Any]], dict[str, Any]],
) -> WireStub:
    """Point the ``AsyncOpenAI`` of ``module`` at an in-process server."""

    stub = WireStub(respond)
    mocker.patch.object(module, "AsyncOpenAI", stub.build)
    return stub
