"""Unit tests for :mod:`tree.models.openrouter`."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openai
import pytest

from tree.memory.rag.embedding_text import embed_in_batches
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.openrouter import OpenRouterEmbeddingModel, OpenRouterLLM


def _response(*, status: int = 200, json_data: object = None) -> AsyncMock:
    resp = AsyncMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_data if json_data is not None else {})
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _session(*responses: AsyncMock) -> tuple[AsyncMock, MagicMock]:
    post = MagicMock(side_effect=list(responses))
    session = AsyncMock()
    session.post = post
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session, post


def _ok(vectors: list[list[float]], cost: float | None = None) -> dict:
    usage: dict = {"prompt_tokens": 5, "total_tokens": 5}
    if cost is not None:
        usage["cost"] = cost
    return {
        "data": [{"index": i, "embedding": v} for i, v in enumerate(vectors)],
        "usage": usage,
    }


@pytest.fixture
def model() -> OpenRouterEmbeddingModel:
    return OpenRouterEmbeddingModel(
        api_key="test-key",
        model="openai/text-embedding-3-small",
        dimensions=3,
        rate_limit_backoff_seconds=(0.0, 0.0),
    )


class TestEmbeddingInit:
    def test_raises_on_empty_api_key(self) -> None:
        with pytest.raises(ModelError, match="OpenRouter API key is required"):
            OpenRouterEmbeddingModel(api_key="", model="m", dimensions=3)

    def test_dimensions_is_the_configured_value(self, model) -> None:
        assert model.dimensions == 3


class TestEmbed:
    async def test_empty_input_makes_no_request(self, model) -> None:
        with patch("tree.models.openrouter.aiohttp.ClientSession") as cls:
            assert await model.embed([]) == []
        cls.assert_not_called()

    async def test_payload_carries_model_dimensions_and_role(self, model) -> None:
        session, post = _session(_response(json_data=_ok([[1.0, 0.0, 0.0]])))
        with patch(
            "tree.models.openrouter.aiohttp.ClientSession", return_value=session
        ):
            await model.embed(["hello"], input_type="query")

        url = post.call_args.args[0]
        payload = post.call_args.kwargs["json"]
        headers = post.call_args.kwargs["headers"]
        assert url == "https://openrouter.ai/api/v1/embeddings"
        assert payload == {
            "model": "openai/text-embedding-3-small",
            "input": ["hello"],
            "dimensions": 3,
            "encoding_format": "float",
            "input_type": "query",
        }
        assert headers["Authorization"] == "Bearer test-key"

    async def test_no_role_leaves_input_type_out(self, model) -> None:
        session, post = _session(_response(json_data=_ok([[1.0, 0.0, 0.0]])))
        with patch(
            "tree.models.openrouter.aiohttp.ClientSession", return_value=session
        ):
            await model.embed(["hello"])

        assert "input_type" not in post.call_args.kwargs["json"]

    async def test_vectors_come_back_in_input_order(self, model) -> None:
        body = {
            "data": [
                {"index": 1, "embedding": [0.0, 1.0, 0.0]},
                {"index": 0, "embedding": [1.0, 0.0, 0.0]},
            ]
        }
        session, _ = _session(_response(json_data=body))
        with patch(
            "tree.models.openrouter.aiohttp.ClientSession", return_value=session
        ):
            vectors = await model.embed(["a", "b"])

        assert vectors == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]

    async def test_records_cost_from_usage(self, model) -> None:
        session, _ = _session(_response(json_data=_ok([[1.0, 0.0, 0.0]], cost=0.002)))
        with (
            patch("tree.models.openrouter.aiohttp.ClientSession", return_value=session),
            patch("tree.models.openrouter.record_embedding_usage") as record,
        ):
            await model.embed(["hello"])

        record.assert_called_once_with(
            provider="openrouter",
            model="openai/text-embedding-3-small",
            total_tokens=5,
            total_cost=0.002,
        )

    async def test_retries_429_then_succeeds(self, model) -> None:
        session, post = _session(
            _response(status=429, json_data={"error": {"message": "slow down"}}),
            _response(json_data=_ok([[1.0, 0.0, 0.0]])),
        )
        with patch(
            "tree.models.openrouter.aiohttp.ClientSession", return_value=session
        ):
            vectors = await model.embed(["hello"])

        assert vectors == [[1.0, 0.0, 0.0]]
        assert post.call_count == 2

    async def test_429_exhaustion_raises_with_anchor_and_status(self, model) -> None:
        session, post = _session(
            *[_response(status=429, json_data={"error": "x"}) for _ in range(3)]
        )
        with (
            patch("tree.models.openrouter.aiohttp.ClientSession", return_value=session),
            pytest.raises(ExtractionError, match="rate-limit retries exhausted") as exc,
        ):
            await model.embed(["hello"])

        assert exc.value.status_code == 429
        assert post.call_count == 3

    async def test_non_200_fails_fast_with_status(self, model) -> None:
        session, post = _session(
            _response(status=400, json_data={"error": {"message": "bad input"}})
        )
        with (
            patch("tree.models.openrouter.aiohttp.ClientSession", return_value=session),
            pytest.raises(ExtractionError, match="error 400") as exc,
        ):
            await model.embed(["hello"])

        assert exc.value.status_code == 400
        assert post.call_count == 1

    async def test_missing_data_raises(self, model) -> None:
        session, _ = _session(_response(json_data={"usage": {}}))
        with (
            patch("tree.models.openrouter.aiohttp.ClientSession", return_value=session),
            pytest.raises(ExtractionError, match="unexpected response"),
        ):
            await model.embed(["hello"])

    async def test_wrong_width_raises_without_status(self, model) -> None:
        session, _ = _session(_response(json_data=_ok([[1.0, 0.0]])))
        with (
            patch("tree.models.openrouter.aiohttp.ClientSession", return_value=session),
            pytest.raises(ExtractionError, match="returned 2-d vectors") as exc,
        ):
            await model.embed(["hello"])

        assert exc.value.status_code is None

    async def test_every_attempt_acquires_one_slot(self, model) -> None:
        session, _ = _session(
            _response(status=429, json_data={"error": "x"}),
            _response(json_data=_ok([[1.0, 0.0, 0.0]])),
        )
        with (
            patch("tree.models.openrouter.aiohttp.ClientSession", return_value=session),
            patch(
                "tree.models.openrouter.acquire_embedding_slot", new_callable=AsyncMock
            ) as acquire,
        ):
            await model.embed(["hello"])

        assert acquire.await_count == 2

    async def test_empty_input_acquires_no_slot(self, model) -> None:
        with patch(
            "tree.models.openrouter.acquire_embedding_slot", new_callable=AsyncMock
        ) as acquire:
            await model.embed([])

        acquire.assert_not_awaited()

    async def test_runs_under_the_shared_batcher(self, model) -> None:
        session, post = _session(
            _response(json_data=_ok([[1.0, 0.0, 0.0]])),
            _response(json_data=_ok([[0.0, 1.0, 0.0]])),
        )
        with patch(
            "tree.models.openrouter.aiohttp.ClientSession", return_value=session
        ):
            vectors = await embed_in_batches(["a", "b"], model, max_inputs=1)

        assert vectors == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        assert post.call_count == 2


def _completion(content: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=None,
    )


@pytest.fixture
def llm() -> OpenRouterLLM:
    return OpenRouterLLM(api_key="test-key", model="google/gemini-4-hydrogen")


def _patch_create(llm: OpenRouterLLM, **kwargs) -> AsyncMock:
    create = AsyncMock(**kwargs)
    llm._client = MagicMock()
    llm._client.chat.completions.create = create
    return create


class TestLLM:
    def test_raises_on_empty_api_key(self) -> None:
        with pytest.raises(ModelError, match="OpenRouter API key is required"):
            OpenRouterLLM(api_key="", model="m")

    def test_points_the_client_at_openrouter(self, llm) -> None:
        assert str(llm._client.base_url) == "https://openrouter.ai/api/v1/"

    async def test_sends_json_mode_and_system_message(self, llm) -> None:
        create = _patch_create(llm, return_value=_completion('{"a": 1}'))

        result = await llm.generate_json("prompt", system="sys")

        assert result == {"a": 1}
        kwargs = create.call_args.kwargs
        assert kwargs["model"] == "google/gemini-4-hydrogen"
        assert kwargs["response_format"] == {"type": "json_object"}
        assert kwargs["temperature"] == 0
        assert kwargs["messages"] == [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "prompt"},
        ]

    async def test_empty_response_raises(self, llm) -> None:
        _patch_create(llm, return_value=_completion(None))

        with pytest.raises(ExtractionError, match="empty response"):
            await llm.generate_json("prompt")

    async def test_invalid_json_raises(self, llm) -> None:
        _patch_create(llm, return_value=_completion("Sure! here"))

        with pytest.raises(ExtractionError, match="invalid JSON"):
            await llm.generate_json("prompt")

    async def test_non_object_json_raises(self, llm) -> None:
        _patch_create(llm, return_value=_completion("[1, 2]"))

        with pytest.raises(ExtractionError, match="not an object"):
            await llm.generate_json("prompt")

    async def test_api_error_carries_status(self, llm) -> None:
        request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
        error = openai.RateLimitError(
            "rate limited", response=httpx.Response(429, request=request), body=None
        )
        _patch_create(llm, side_effect=error)

        with pytest.raises(ExtractionError, match="OpenRouter API call failed") as exc:
            await llm.generate_json("prompt")

        assert exc.value.status_code == 429
