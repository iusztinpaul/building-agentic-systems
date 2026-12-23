"""Client for the Voyage AI text embeddings API.

Model keys issued by Atlas work on ``ai.mongodb.com`` and not on
``api.voyageai.com``.

API docs: https://docs.voyageai.com/docs/embeddings
"""

import asyncio
import logging

import aiohttp

from tree.config.app_config import app_config
from tree.models.base import (
    BaseEmbeddingModel,
    EmbeddingRole,
    vectors_in_input_order,
)
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.throttle import RATE_LIMIT_BACKOFF_SECONDS, acquire_embedding_slot
from tree.observability import record_embedding_usage, track

logger = logging.getLogger(__name__)

_API_URL = "https://ai.mongodb.com/v1/embeddings"


def _record_voyage_cost(model: str, body: dict) -> None:
    """Record usage and cost in Opik. Errors are logged and never raised.

    Opik has no Voyage prices, so the cost comes from the YAML price map.
    """

    try:
        usage = body.get("usage") or {}
        total_tokens = usage.get("total_tokens")
        cost = (
            app_config.observability.cost_for(model, total_tokens)
            if total_tokens is not None
            else 0.0
        )
        record_embedding_usage(
            provider="voyage",
            model=model,
            total_tokens=total_tokens,
            total_cost=cost,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik Voyage cost recording no-op: %s", exc)


_MODEL_NATIVE_DIMENSIONS: dict[str, int] = {
    "voyage-4-large": 1024,
    "voyage-4": 1024,
    "voyage-4-lite": 1024,
    "voyage-code-4": 1024,
    "voyage-3": 1024,
    "voyage-3.5": 1024,
    "voyage-3.5-lite": 1024,
    "voyage-3-large": 1024,
    "voyage-3-lite": 512,
    "voyage-code-3": 1024,
    "voyage-finance-2": 1024,
    "voyage-law-2": 1024,
}


class VoyageTextEmbeddingModel(BaseEmbeddingModel):
    """Embedding model for the Voyage text endpoint.

    The ``voyage-4`` models accept an ``output_dimension`` of 256, 512, 1024 or
    2048.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "voyage-4",
        output_dimension: int | None = None,
        truncation: bool = True,
        timeout: float = 120.0,
        rate_limit_backoff_seconds: tuple[float, ...] = (RATE_LIMIT_BACKOFF_SECONDS),
    ) -> None:
        if not api_key:
            raise ModelError(
                "Voyage API key is required. "
                "Set the VOYAGE_API_KEY environment variable."
            )
        self._api_key = api_key
        self._model = model
        self._output_dimension = output_dimension
        self._truncation = truncation
        self._timeout = timeout
        self._rate_limit_backoff_seconds = rate_limit_backoff_seconds

    @property
    def dimensions(self) -> int:
        """The native sizes come from https://docs.voyageai.com/docs/embeddings."""

        if self._output_dimension is not None:
            return self._output_dimension
        native = _MODEL_NATIVE_DIMENSIONS.get(self._model)
        if native is None:
            raise ModelError(
                f"VoyageTextEmbeddingModel has no explicit `output_dimension` "
                f"and the native dimension for model '{self._model}' is "
                f"unknown. Add it to _MODEL_NATIVE_DIMENSIONS in "
                f"voyage_embedding.py or construct the model with an explicit "
                f"`output_dimension=`."
            )
        return native

    @track(type="llm", name="voyage-text-embed")
    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        """Embed ``texts`` and retry HTTP 429 on the backoff schedule.

        The Voyage free tier allows 3 requests per minute, so a normal run hits
        the limit. The retries of the Prefect task are too few to wait it out.
        Every other HTTP failure raises at once with its ``status_code``.
        """

        if not texts:
            return []

        payload: dict[str, object] = {
            "model": self._model,
            "input": texts,
            "truncation": self._truncation,
        }
        if input_type is not None:
            payload["input_type"] = input_type
        if self._output_dimension is not None:
            payload["output_dimension"] = self._output_dimension

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        backoff_iter = iter(self._rate_limit_backoff_seconds)
        while True:
            try:
                await acquire_embedding_slot()
                timeout = aiohttp.ClientTimeout(total=self._timeout)
                async with aiohttp.ClientSession(
                    timeout=timeout, trust_env=True
                ) as session:
                    async with session.post(
                        _API_URL, json=payload, headers=headers
                    ) as resp:
                        body = await resp.json()

                        if resp.status == 429:
                            detail = body.get("detail", body)
                            try:
                                sleep_s = next(backoff_iter)
                            except StopIteration:
                                raise ExtractionError(
                                    "Voyage text-embeddings API error 429: "
                                    f"rate-limit retries exhausted ({detail})",
                                    status_code=resp.status,
                                ) from None
                            logger.warning(
                                "Voyage 429 (rate limit); sleeping %.1fs "
                                "before retry. detail=%s",
                                sleep_s,
                                detail,
                            )
                            await asyncio.sleep(sleep_s)
                            continue

                        if resp.status != 200:
                            detail = body.get("detail", body)
                            raise ExtractionError(
                                f"Voyage text-embeddings API error "
                                f"{resp.status}: {detail}",
                                status_code=resp.status,
                            )

                        data = body.get("data")
                        if data is None:
                            raise ExtractionError(
                                f"Voyage text-embeddings API returned "
                                f"unexpected response: {body}"
                            )

                        _record_voyage_cost(self._model, body)
                        return vectors_in_input_order(
                            [
                                (item.get("index", position), item["embedding"])
                                for position, item in enumerate(data)
                            ],
                            len(texts),
                            provider="Voyage text-embeddings API",
                        )
            except ExtractionError:
                raise
            except Exception as exc:
                raise ExtractionError(
                    f"Voyage text-embeddings call failed: {exc}"
                ) from exc
