"""Unit tests for the two Voyage clients: text (``/v1/embeddings``) and
multimodal (``/v1/multimodalembeddings``).

They are separate code with one contract, so every test runs against both.
"""

from collections.abc import Callable
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from pytest_mock import MockerFixture

from tests.unit.conftest import patch_sleep
from tree.config.app_config import app_config
from tree.models import voyage_embedding, voyage_multimodal_embedding
from tree.models.base import BaseEmbeddingModel, EmbeddingRole
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.voyage_embedding import VoyageTextEmbeddingModel
from tree.models.voyage_multimodal_embedding import VoyageMultimodalEmbeddingModel

_MODEL_IDS = {
    VoyageTextEmbeddingModel: "voyage-4",
    VoyageMultimodalEmbeddingModel: "voyage-multimodal-3",
}
_MODULES: dict[type, ModuleType] = {
    VoyageTextEmbeddingModel: voyage_embedding,
    VoyageMultimodalEmbeddingModel: voyage_multimodal_embedding,
}


@pytest.fixture(params=list(_MODEL_IDS), ids=lambda cls: cls.__name__)
def client(request: pytest.FixtureRequest) -> type:
    return request.param


@pytest.fixture
def build(client: type) -> Callable[..., BaseEmbeddingModel]:
    def _build(**kwargs: Any) -> BaseEmbeddingModel:
        return client(**{"api_key": "test-key", "model": _MODEL_IDS[client], **kwargs})

    return _build


def _response(status: int, body: dict[str, Any]) -> AsyncMock:
    response = AsyncMock(status=status)
    response.json = AsyncMock(return_value=body)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)
    return response


def _ok(*vectors: list[float], **extra: Any) -> AsyncMock:
    return _response(200, {"data": [{"embedding": v} for v in vectors], **extra})


def _serve(
    mocker: MockerFixture, *answers: AsyncMock | Exception
) -> tuple[MagicMock, MagicMock]:
    """Answer each POST with the next of ``answers``; return the post and the
    session-class spies."""

    session = AsyncMock()
    session.post = MagicMock(side_effect=list(answers))
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session_cls = mocker.patch("aiohttp.ClientSession", return_value=session)
    return session.post, session_cls


class TestConstruction:
    def test_an_empty_api_key_is_refused(self, client: type) -> None:
        with pytest.raises(ModelError, match="VOYAGE_API_KEY"):
            client(api_key="")

    def test_an_explicit_width_wins_over_the_native_one(self, build: Callable) -> None:
        native = build().dimensions

        assert native > 0
        assert build(output_dimension=native // 2).dimensions == native // 2

    def test_an_unknown_model_needs_an_explicit_width(self, build: Callable) -> None:
        with pytest.raises(ModelError, match="native dimension"):
            _ = build(model="voyage-future-7").dimensions
        assert build(model="voyage-future-7", output_dimension=64).dimensions == 64


class TestRequest:
    @pytest.mark.parametrize("role", ["query", "document"])
    async def test_text_client_sends_flat_inputs(
        self, mocker: MockerFixture, role: EmbeddingRole
    ) -> None:
        model = VoyageTextEmbeddingModel(
            api_key="test-key", model="voyage-4", output_dimension=256
        )
        post, _ = _serve(mocker, _ok([0.1], [0.2]))

        assert await model.embed(["a", "b"], input_type=role) == [[0.1], [0.2]]

        assert post.call_args.args == ("https://ai.mongodb.com/v1/embeddings",)
        assert post.call_args.kwargs["json"] == {
            "model": "voyage-4",
            "input": ["a", "b"],
            "truncation": True,
            "input_type": role,
            "output_dimension": 256,
        }

    @pytest.mark.parametrize("role", ["query", "document"])
    async def test_multimodal_client_sends_nested_inputs(
        self, mocker: MockerFixture, role: EmbeddingRole
    ) -> None:
        model = VoyageMultimodalEmbeddingModel(
            api_key="test-key", model="voyage-multimodal-3.5", output_dimension=256
        )
        post, _ = _serve(mocker, _ok([0.1], [0.2]))

        assert await model.embed(["a", "b"], input_type=role) == [[0.1], [0.2]]

        assert post.call_args.args == (
            "https://ai.mongodb.com/v1/multimodalembeddings",
        )
        assert post.call_args.kwargs["json"] == {
            "model": "voyage-multimodal-3.5",
            "inputs": [
                {"content": [{"type": "text", "text": "a"}]},
                {"content": [{"type": "text", "text": "b"}]},
            ],
            "truncation": True,
            "input_type": role,
            "output_dimension": 256,
        }

    async def test_unset_options_stay_out_of_the_payload(
        self, mocker: MockerFixture, build: Callable
    ) -> None:
        post, _ = _serve(mocker, _ok([0.1]))

        await build().embed(["a"])

        payload = post.call_args.kwargs["json"]
        assert "input_type" not in payload
        assert "output_dimension" not in payload

    async def test_authenticates_and_honours_the_proxy_environment(
        self, mocker: MockerFixture, build: Callable
    ) -> None:
        """aiohttp ignores ``HTTPS_PROXY`` unless ``trust_env=True``."""

        post, session_cls = _serve(mocker, _ok([0.1]))

        await build().embed(["a"])

        assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"
        assert session_cls.call_args.kwargs["trust_env"] is True

    async def test_empty_input_sends_nothing_and_takes_no_slot(
        self, mocker: MockerFixture, build: Callable
    ) -> None:
        rate_limit = mocker.patch(
            "tree.models.throttle.rate_limit", new_callable=AsyncMock
        )
        post, _ = _serve(mocker)

        assert await build().embed([]) == []

        post.assert_not_called()
        rate_limit.assert_not_awaited()


class TestResponse:
    async def test_a_reordered_response_comes_back_in_input_order(
        self, mocker: MockerFixture, build: Callable
    ) -> None:
        data = [{"index": i, "embedding": [float(i)]} for i in (2, 0, 1)]
        _serve(mocker, _response(200, {"data": data}))

        assert await build().embed(["a", "b", "c"]) == [[0.0], [1.0], [2.0]]

    @pytest.mark.parametrize(
        "body",
        [
            {"data": [{"index": 0, "embedding": [0.1]}]},
            {"object": "list"},
        ],
        ids=["fewer-vectors-than-inputs", "no-data"],
    )
    async def test_a_malformed_200_raises_without_a_status(
        self, mocker: MockerFixture, build: Callable, body: dict[str, Any]
    ) -> None:
        _serve(mocker, _response(200, body))

        with pytest.raises(ExtractionError) as exc_info:
            await build().embed(["a", "b"])

        assert exc_info.value.status_code is None

    async def test_a_transport_failure_is_an_extraction_error(
        self, mocker: MockerFixture, build: Callable
    ) -> None:
        _serve(mocker, aiohttp.ClientError("connection refused"))

        with pytest.raises(ExtractionError, match="connection refused"):
            await build().embed(["a"])


class TestStatusCodes:
    @pytest.mark.parametrize("status", [400, 401, 500])
    async def test_any_status_but_429_fails_fast_and_is_carried(
        self, mocker: MockerFixture, client: type, build: Callable, status: int
    ) -> None:
        sleep = patch_sleep(mocker, _MODULES[client].__name__)
        post, _ = _serve(mocker, _response(status, {"detail": "nope"}))

        with pytest.raises(ExtractionError, match="nope") as exc_info:
            await build().embed(["a"])

        assert exc_info.value.status_code == status
        assert post.call_count == 1
        sleep.assert_not_awaited()

    async def test_a_429_backs_off_and_takes_a_fresh_slot_per_attempt(
        self, mocker: MockerFixture, client: type, build: Callable
    ) -> None:
        sleep = patch_sleep(mocker, _MODULES[client].__name__)
        rate_limit = mocker.patch(
            "tree.models.throttle.rate_limit", new_callable=AsyncMock
        )
        throttled = _response(429, {"detail": "throttled"})
        post, _ = _serve(mocker, throttled, throttled, _ok([0.1]))

        vectors = await build(rate_limit_backoff_seconds=(0.1, 0.2, 0.4)).embed(["a"])

        assert vectors == [[0.1]]
        assert [call.args for call in sleep.await_args_list] == [(0.1,), (0.2,)]
        assert post.call_count == rate_limit.await_count == 3

    async def test_an_exhausted_backoff_raises_with_status_429(
        self, mocker: MockerFixture, client: type, build: Callable
    ) -> None:
        patch_sleep(mocker, _MODULES[client].__name__)
        post, _ = _serve(mocker, *[_response(429, {"detail": "x"})] * 5)

        with pytest.raises(
            ExtractionError, match="rate-limit retries exhausted"
        ) as exc_info:
            await build(rate_limit_backoff_seconds=(0.1, 0.1)).embed(["a"])

        assert exc_info.value.status_code == 429
        assert post.call_count == 3


class TestCostRecording:
    @pytest.mark.parametrize(
        ("body", "tokens", "cost"),
        [
            ({"usage": {"total_tokens": 500_000}}, 500_000, 2.0),
            ({}, None, 0.0),
        ],
        ids=["usage", "no-usage"],
    )
    async def test_tokens_are_billed_at_the_price_map_rate(
        self,
        mocker: MockerFixture,
        monkeypatch: pytest.MonkeyPatch,
        client: type,
        build: Callable,
        body: dict[str, Any],
        tokens: int | None,
        cost: float,
    ) -> None:
        record = mocker.patch.object(_MODULES[client], "record_embedding_usage")
        monkeypatch.setitem(
            app_config.observability.embedding_price_per_1m_tokens,
            _MODEL_IDS[client],
            4.0,
        )
        _serve(mocker, _ok([0.1], **body))

        await build().embed(["a"])

        record.assert_called_once_with(
            provider="voyage",
            model=_MODEL_IDS[client],
            total_tokens=tokens,
            total_cost=pytest.approx(cost),
        )

    async def test_a_recording_failure_does_not_break_embed(
        self, mocker: MockerFixture, client: type, build: Callable
    ) -> None:
        mocker.patch.object(
            _MODULES[client],
            "record_embedding_usage",
            side_effect=RuntimeError("opik down"),
        )
        _serve(mocker, _ok([0.1], usage={"total_tokens": 10}))

        assert await build().embed(["a"]) == [[0.1]]
