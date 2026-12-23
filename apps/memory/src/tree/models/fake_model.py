import random
from typing import Any

from tree.config.app_config import app_config
from tree.models.base import BaseLLM, BaseEmbeddingModel, EmbeddingRole


class FakeLLM(BaseLLM):
    """LLM for tests. It returns ``responses`` in order, then empty graphs."""

    def __init__(self, responses: list[dict[str, Any]] | None = None) -> None:
        self._responses = list(responses) if responses else []
        self._call_count = 0

    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        if self._call_count < len(self._responses):
            result = self._responses[self._call_count]
        else:
            result = {"nodes": [], "edges": []}
        self._call_count += 1
        return result

    @property
    def call_count(self) -> int:
        return self._call_count


class FakeEmbeddingModel(BaseEmbeddingModel):
    """Embedding model for tests. It returns zero vectors."""

    def __init__(self, dimensions: int | None = None) -> None:
        dimensions = dimensions or app_config.models.search_embedding.dimensions
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        return [[0.0] * self._dimensions for _ in texts]


class MockEmbeddingModel(BaseEmbeddingModel):
    """Embedding model for runs without a provider API. It returns random vectors."""

    def __init__(self, dimensions: int | None = None) -> None:
        dimensions = dimensions or app_config.models.search_embedding.dimensions
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        return [[random.random() for _ in range(self._dimensions)] for _ in texts]
