import json
import logging
from typing import Any

from google import genai
from google.genai.types import GenerateContentConfig

from tree.config.app_config import app_config
from tree.models.base import (
    BaseEmbeddingModel,
    BaseLLM,
    EmbeddingRole,
    vectors_in_input_order,
)
from tree.models.exceptions import ExtractionError
from tree.observability import track_genai_client

logger = logging.getLogger(__name__)

_ROLE_TO_TASK_TYPE: dict[EmbeddingRole, str] = {
    "query": "RETRIEVAL_QUERY",
    "document": "RETRIEVAL_DOCUMENT",
}


class GeminiLLM(BaseLLM):
    def __init__(self, api_key: str, model: str | None = None) -> None:
        model = model or app_config.models.llm.model
        self._client = track_genai_client(genai.Client(api_key=api_key))
        self._model = model

    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        config = GenerateContentConfig(
            response_mime_type="application/json",
        )
        if system:
            config.system_instruction = system

        try:
            response = await self._client.aio.models.generate_content(
                model=self._model,
                contents=prompt,
                config=config,
            )
        except Exception as exc:
            raise ExtractionError(f"Gemini API call failed: {exc}") from exc

        text = response.text
        if not text:
            raise ExtractionError("Gemini returned an empty response")

        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExtractionError(
                f"Gemini returned invalid JSON: {text[:200]}"
            ) from exc


class GeminiEmbeddingModel(BaseEmbeddingModel):
    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        dimensions: int | None = None,
    ) -> None:
        model = model or app_config.models.search_embedding.model
        dimensions = dimensions or app_config.models.search_embedding.dimensions
        self._client = track_genai_client(genai.Client(api_key=api_key))
        self._model = model
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        """Embed ``texts`` with the **Embedding role** sent as Gemini's ``task_type``.

        The Gemini docs say that ``gemini-embedding-2`` does not support
        ``task_type``. The API accepts and ignores it there, so this client keeps
        no list of supported models. A role without a mapping is not sent.
        """

        config: dict[str, Any] = {"output_dimensionality": self._dimensions}
        task_type = _ROLE_TO_TASK_TYPE.get(input_type) if input_type else None
        if task_type:
            config["task_type"] = task_type

        try:
            response = await self._client.aio.models.embed_content(
                model=self._model,
                contents=texts,
                config=config,
            )
        except Exception as exc:
            raise ExtractionError(f"Gemini embedding call failed: {exc}") from exc

        return vectors_in_input_order(
            [(i, e.values or []) for i, e in enumerate(response.embeddings or [])],
            len(texts),
            provider="Gemini embeddings API",
        )
