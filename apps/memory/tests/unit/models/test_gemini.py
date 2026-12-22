import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_mock import MockerFixture

from tree.models.exceptions import ExtractionError
from tree.models.gemini import GeminiEmbeddingModel, GeminiLLM


@pytest.fixture()
def models_api(mocker: MockerFixture) -> MagicMock:
    """The async ``models`` namespace of the genai client."""

    client = MagicMock()
    mocker.patch("tree.models.gemini.genai.Client", return_value=client)
    return client.aio.models


class TestGeminiLLM:
    async def test_returns_the_parsed_json_and_sends_the_system_prompt(
        self, models_api: MagicMock
    ) -> None:
        expected = {"nodes": [{"name": "AI"}]}
        models_api.generate_content = AsyncMock(
            return_value=MagicMock(text=json.dumps(expected))
        )

        result = await GeminiLLM(api_key="fake-key", model="gemini-x").generate_json(
            "Extract entities", system="You are helpful"
        )

        assert result == expected
        sent = models_api.generate_content.call_args.kwargs
        assert sent["model"] == "gemini-x"
        assert sent["contents"] == "Extract entities"
        assert sent["config"].system_instruction == "You are helpful"
        assert sent["config"].response_mime_type == "application/json"

    async def test_an_api_error_is_an_extraction_error(
        self, models_api: MagicMock
    ) -> None:
        models_api.generate_content = AsyncMock(side_effect=RuntimeError("API down"))

        with pytest.raises(ExtractionError, match="API down"):
            await GeminiLLM(api_key="fake-key", model="gemini-x").generate_json("p")

    @pytest.mark.parametrize("text", ["", None, "not valid json {{"])
    async def test_an_unusable_answer_is_an_extraction_error(
        self, models_api: MagicMock, text: str | None
    ) -> None:
        models_api.generate_content = AsyncMock(return_value=MagicMock(text=text))

        with pytest.raises(ExtractionError):
            await GeminiLLM(api_key="fake-key", model="gemini-x").generate_json("p")


class TestGeminiEmbeddingModel:
    async def _embed(
        self,
        models_api: MagicMock,
        values: list[list[float] | None],
        texts: list[str],
        **kwargs: Any,
    ) -> tuple[list[list[float]], dict[str, Any]]:
        """Embed ``texts``; return the vectors and the request that was sent."""

        models_api.embed_content = AsyncMock(
            return_value=MagicMock(embeddings=[MagicMock(values=v) for v in values])
        )
        model = GeminiEmbeddingModel(
            api_key="fake-key", model="gemini-embedding-x", dimensions=256
        )
        vectors = await model.embed(texts, **kwargs)
        return vectors, models_api.embed_content.call_args.kwargs

    async def test_embeds_the_texts_at_the_configured_width(
        self, models_api: MagicMock
    ) -> None:
        vectors, sent = await self._embed(
            models_api, [[0.1, 0.2], [0.3, 0.4]], ["hello", "world"]
        )

        assert vectors == [[0.1, 0.2], [0.3, 0.4]]
        assert sent == {
            "model": "gemini-embedding-x",
            "contents": ["hello", "world"],
            "config": {"output_dimensionality": 256},
        }

    async def test_a_missing_embedding_is_an_error_not_a_shifted_row(
        self, models_api: MagicMock
    ) -> None:
        with pytest.raises(ExtractionError):
            await self._embed(models_api, [[0.1]], ["hello", "world"])

    async def test_an_embedding_without_values_is_an_empty_row(
        self, models_api: MagicMock
    ) -> None:
        vectors, _ = await self._embed(models_api, [None], ["hello"])

        assert vectors == [[]]

    async def test_an_api_error_is_an_extraction_error(
        self, models_api: MagicMock
    ) -> None:
        models_api.embed_content = AsyncMock(side_effect=RuntimeError("API down"))
        model = GeminiEmbeddingModel(
            api_key="fake-key", model="gemini-embedding-x", dimensions=256
        )

        with pytest.raises(ExtractionError, match="API down"):
            await model.embed(["hello"])

    @pytest.mark.parametrize(
        ("role", "task_type"),
        [
            ("query", {"task_type": "RETRIEVAL_QUERY"}),
            ("document", {"task_type": "RETRIEVAL_DOCUMENT"}),
            (None, {}),
            ("clustering", {}),
        ],
    )
    async def test_the_role_becomes_the_task_type_and_an_unknown_one_is_ignored(
        self, models_api: MagicMock, role: Any, task_type: dict[str, str]
    ) -> None:
        _, sent = await self._embed(models_api, [[0.1]], ["hello"], input_type=role)

        assert sent["config"] == {"output_dimensionality": 256, **task_type}
