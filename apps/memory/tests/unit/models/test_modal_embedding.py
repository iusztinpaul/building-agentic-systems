"""Unit tests for :mod:`tree.models.modal_embedding`.

The REAL ``AsyncOpenAI`` runs over an in-process transport, and the three
server helpers of the warm body are faked. Cold-start mechanics belong to the
gate (``test_modal_warmup.py``).
"""

import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from pytest_mock import MockerFixture

from tests.unit.conftest import patch_sleep
from tests.unit.models.modal_fixtures import (
    EMBEDDING,
    PLAIN_EMBEDDING,
    WireStub,
    install_catalog,
    patch_server,
    patch_wire,
)
from tree.config.app_config import app_config
from tree.models import modal_embedding
from tree.models.base import EmbeddingRole
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_embedding import ModalEmbeddingModel

_URL = "https://acme--embed.modal.run"
_BEARER = "wk-1.ws-2"


def _body(
    vectors: list[list[float]], indices: list[int] | None = None, usage: int = 3
) -> dict[str, Any]:
    return {
        "object": "list",
        "model": "served/stub",
        "data": [
            {"object": "embedding", "index": index, "embedding": vector}
            for index, vector in zip(
                indices or range(len(vectors)), vectors, strict=True
            )
        ],
        "usage": {"prompt_tokens": usage, "total_tokens": usage},
    }


@pytest.fixture(autouse=True)
def server(mocker: MockerFixture) -> SimpleNamespace:
    install_catalog(mocker)
    return patch_server(mocker, modal_embedding, url=_URL, served_model="served/embed")


@pytest.fixture(autouse=True)
def wire(mocker: MockerFixture) -> WireStub:
    """Answers one native-width vector per input."""

    return patch_wire(
        mocker,
        modal_embedding,
        lambda body: _body([[3.0, 4.0, 1.0, 1.0]] * len(body["input"])),
    )


def _model(repo_id: str = EMBEDDING.repo_id, **kwargs: Any) -> ModalEmbeddingModel:
    return ModalEmbeddingModel(proxy_token=_BEARER, model=repo_id, **kwargs)


class TestConstruction:
    def test_an_empty_proxy_token_is_refused(self) -> None:
        with pytest.raises(ModelError, match="MODAL_PROXY_TOKEN_ID"):
            ModalEmbeddingModel(proxy_token="", model=EMBEDDING.repo_id)

    @pytest.mark.parametrize(
        ("repo_id", "requested", "expected"),
        [
            (EMBEDDING.repo_id, None, 4),
            (EMBEDDING.repo_id, 4, 4),
            (EMBEDDING.repo_id, 2, 2),
            (PLAIN_EMBEDDING.repo_id, 3, 3),
        ],
    )
    def test_a_width_the_model_can_produce_is_accepted(
        self, repo_id: str, requested: int | None, expected: int
    ) -> None:
        assert _model(repo_id, dimensions=requested).dimensions == expected

    @pytest.mark.parametrize(
        ("repo_id", "requested"), [(EMBEDDING.repo_id, 3), (PLAIN_EMBEDDING.repo_id, 2)]
    )
    def test_a_width_the_model_cannot_produce_is_refused(
        self, repo_id: str, requested: int
    ) -> None:
        with pytest.raises(ModelError, match=f"cannot produce {requested}-d"):
            _model(repo_id, dimensions=requested)


class TestWarm:
    async def test_the_first_embed_warms_once_through_proxy_auth(
        self, server: SimpleNamespace
    ) -> None:
        model = _model(warmup_deadline_s=42.0)

        await model.ensure_warm()
        await model.embed(["cats"])
        await model.embed(["dogs"])

        server.resolve.assert_awaited_once_with(EMBEDDING)
        server.poll.assert_awaited_once_with(
            f"{_URL}/health", {"Authorization": f"Bearer {_BEARER}"}, deadline_s=42.0
        )
        server.served.assert_awaited_once_with(_URL, _BEARER, default=EMBEDDING.repo_id)

    async def test_the_deadline_defaults_to_the_configured_budget(
        self, server: SimpleNamespace
    ) -> None:
        await _model().ensure_warm()

        deadline = server.poll.await_args.kwargs["deadline_s"]
        assert deadline == app_config.modal.warmup_deadline_s

    @pytest.mark.parametrize(
        "failure",
        [ModelError("HTTP 401"), ExtractionError("gave up", status_code=503)],
        ids=["configuration", "retryable"],
    )
    async def test_a_warm_failure_propagates_unchanged_and_embeds_nothing(
        self, server: SimpleNamespace, wire: WireStub, failure: ModelError
    ) -> None:
        server.poll.side_effect = failure

        with pytest.raises(ModelError) as exc_info:
            await _model().embed(["cats"])

        assert exc_info.value is failure
        assert wire.requests == []

    async def test_a_cold_answer_re_warms_once_and_retries_on_the_new_client(
        self, server: SimpleNamespace, wire: WireStub
    ) -> None:
        model = _model()
        await model.ensure_warm()
        server.served.return_value = "served/after-rewarm"
        wire.failures = [503]

        assert len(await model.embed(["cats"])) == 1

        assert server.poll.await_count == 2
        assert len(wire.clients) == 2
        assert [body["model"] for body in wire.bodies] == [
            "served/embed",
            "served/after-rewarm",
        ]

    def test_the_warm_key_identifies_the_server(self) -> None:
        assert _model().warm_key == _model(dimensions=2).warm_key
        assert _model().warm_key != _model(PLAIN_EMBEDDING.repo_id).warm_key


class TestRequest:
    @pytest.mark.parametrize(
        ("role", "text"),
        [("query", "Query: cats"), ("document", "Doc: cats"), (None, "cats")],
    )
    async def test_what_reaches_the_wire(
        self, wire: WireStub, role: EmbeddingRole | None, text: str
    ) -> None:
        """No ``dimensions``: vLLM answers 400 to it. No base64: an engine need
        not implement it."""

        await _model(dimensions=2).embed(["cats"], input_type=role)

        (request,) = wire.requests
        assert str(request.url) == f"{_URL}/v1/embeddings"
        assert request.headers["authorization"] == f"Bearer {_BEARER}"
        assert wire.bodies == [
            {"model": "served/embed", "input": [text], "encoding_format": "float"}
        ]

    async def test_an_empty_batch_wakes_nothing(
        self, mocker: MockerFixture, server: SimpleNamespace, wire: WireStub
    ) -> None:
        acquire = mocker.patch.object(
            modal_embedding, "acquire_embedding_slot", AsyncMock()
        )

        assert await _model().embed([]) == []

        server.resolve.assert_not_awaited()
        server.poll.assert_not_awaited()
        acquire.assert_not_awaited()
        assert wire.requests == []


class TestVectors:
    async def test_the_native_width_is_returned_unchanged(self) -> None:
        assert await _model().embed(["cats"]) == [[3.0, 4.0, 1.0, 1.0]]

    async def test_a_smaller_width_is_truncated_and_unit_length(self) -> None:
        (vector,) = await _model(dimensions=2).embed(["cats"])

        assert vector == pytest.approx([0.6, 0.8])
        assert math.hypot(*vector) == pytest.approx(1.0)

    async def test_a_reordered_response_comes_back_in_input_order(
        self, wire: WireStub
    ) -> None:
        wire.respond = lambda body: _body(
            [[float(i)] * 4 for i in (2, 0, 1)], indices=[2, 0, 1]
        )

        vectors = await _model().embed(["a", "b", "c"])

        assert [vector[0] for vector in vectors] == [0.0, 1.0, 2.0]

    @pytest.mark.parametrize(
        "vectors",
        [
            [[1.0] * 4, [1.0] * 2],
            [[1.0] * 4, [1.0] * 5],
            [[1.0] * 4],
        ],
        ids=["one-narrower", "one-wider", "one-missing"],
    )
    async def test_a_response_that_breaks_the_catalog_width_or_count_raises(
        self, wire: WireStub, vectors: list[list[float]]
    ) -> None:
        """Even when the wrong width IS the one the caller asked for."""

        wire.respond = lambda body: _body(vectors)

        with pytest.raises(ExtractionError) as exc_info:
            await _model(dimensions=2).embed(["a", "b"])

        assert exc_info.value.status_code is None


class TestFailures:
    @pytest.mark.parametrize("status", [400, 401, 404])
    async def test_a_4xx_is_carried_and_never_re_warms(
        self, server: SimpleNamespace, wire: WireStub, status: int
    ) -> None:
        """Only a 400 is a content rejection the batcher may skip."""

        wire.failures = [status]

        with pytest.raises(ExtractionError) as exc_info:
            await _model().embed(["cats"])

        assert exc_info.value.status_code == status
        assert len(wire.requests) == 1
        assert server.poll.await_count == 1

    async def test_a_lone_surrogate_is_a_content_rejection(
        self, wire: WireStub
    ) -> None:
        """The SDK cannot encode it, so nothing is sent."""

        with pytest.raises(ExtractionError) as exc_info:
            await _model().embed(["bad \ud800 surrogate"])

        assert exc_info.value.status_code == 400
        assert wire.requests == []

    async def test_a_server_that_stays_cold_surfaces_its_5xx(
        self, wire: WireStub
    ) -> None:
        wire.failures = [503, 503]

        with pytest.raises(ExtractionError) as exc_info:
            await _model().embed(["cats"])

        assert exc_info.value.status_code == 503

    async def test_a_timeout_is_sent_once_and_names_the_knob(
        self, mocker: MockerFixture, server: SimpleNamespace, wire: WireStub
    ) -> None:
        """No ``status_code``: a slow server is not a poison input."""

        mocker.patch.object(app_config.modal, "request_timeout_s", 45.0)
        wire.failures = [httpx.ReadTimeout("timed out")]

        with pytest.raises(
            ExtractionError, match="45s.*TREE_MODAL__REQUEST_TIMEOUT_S"
        ) as exc_info:
            await _model().embed(["cats"])

        assert exc_info.value.status_code is None
        assert wire.clients[0].timeout == 45.0
        assert len(wire.requests) == 1
        assert server.poll.await_count == 1

    async def test_a_429_backs_off_and_takes_a_fresh_slot_per_attempt(
        self, mocker: MockerFixture, wire: WireStub
    ) -> None:
        sleep = patch_sleep(mocker, modal_embedding.__name__)
        acquire = mocker.patch.object(
            modal_embedding, "acquire_embedding_slot", AsyncMock()
        )
        wire.failures = [429, 429]

        vectors = await _model(rate_limit_backoff_seconds=(2.0, 4.0)).embed(["cats"])

        assert len(vectors) == 1
        assert [call.args for call in sleep.await_args_list] == [(2.0,), (4.0,)]
        assert len(wire.requests) == acquire.await_count == 3

    async def test_an_exhausted_backoff_raises_429(
        self, mocker: MockerFixture, wire: WireStub
    ) -> None:
        patch_sleep(mocker, modal_embedding.__name__)
        wire.failures = [429] * 5

        with pytest.raises(
            ExtractionError, match="rate-limit retries exhausted"
        ) as exc_info:
            await _model(rate_limit_backoff_seconds=(1.0, 1.0)).embed(["cats"])

        assert exc_info.value.status_code == 429
        assert len(wire.requests) == 3


class TestUsage:
    @pytest.mark.parametrize("tokens", [42, None])
    async def test_tokens_are_recorded_for_free_under_the_repo_id(
        self, mocker: MockerFixture, wire: WireStub, tokens: int | None
    ) -> None:
        """The served id is an accident of the recipe; cost tables know the
        repo id."""

        record = mocker.patch.object(modal_embedding, "record_embedding_usage")
        body = _body([[1.0] * 4], usage=tokens or 0)
        if tokens is None:
            del body["usage"]
        wire.respond = lambda _: body

        await _model().embed(["cats"])

        record.assert_called_once_with(
            provider="modal",
            model=EMBEDDING.repo_id,
            total_tokens=tokens,
            total_cost=0.0,
        )

    async def test_a_recording_failure_does_not_break_embed(
        self, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(
            modal_embedding,
            "record_embedding_usage",
            side_effect=RuntimeError("opik down"),
        )

        assert len(await _model().embed(["cats"])) == 1
