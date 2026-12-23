"""Client for the Voyage AI multimodal embeddings API. It sends text only.

API docs: https://docs.voyageai.com/docs/multimodal-embeddings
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

_API_URL = "https://ai.mongodb.com/v1/multimodalembeddings"


def _record_voyage_cost(model: str, body: dict) -> None:
    """Record usage and cost in Opik. Errors are logged and never raised."""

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
    "voyage-multimodal-3": 1024,
    "voyage-multimodal-3.5": 1024,
}


class VoyageMultimodalEmbeddingModel(BaseEmbeddingModel):
    """Embedding model for the Voyage multimodal endpoint.

    ``voyage-multimodal-3.5`` accepts an ``output_dimension`` of 256, 512, 1024
    or 2048.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "voyage-multimodal-3",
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
        """The native sizes come from https://docs.voyageai.com/docs/multimodal-embeddings."""

        if self._output_dimension is not None:
            return self._output_dimension
        native = _MODEL_NATIVE_DIMENSIONS.get(self._model)
        if native is None:
            raise ModelError(
                f"VoyageMultimodalEmbeddingModel has no explicit "
                f"`output_dimension` and the native dimension for model "
                f"'{self._model}' is unknown. Add it to "
                f"_MODEL_NATIVE_DIMENSIONS in voyage_multimodal_embedding.py "
                f"or construct the model with an explicit `output_dimension=`."
            )
        return native

    @track(type="llm", name="voyage-multimodal-embed")
    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        """Embed ``texts`` and retry HTTP 429 on the backoff schedule.

        Every other HTTP failure raises at once with its ``status_code``.
        """

        if not texts:
            return []

        inputs = [{"content": [{"type": "text", "text": t}]} for t in texts]

        payload: dict[str, object] = {
            "model": self._model,
            "inputs": inputs,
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
                                    "Voyage multimodal API error 429: "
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
                                f"Voyage multimodal API error {resp.status}: {detail}",
                                status_code=resp.status,
                            )

                        data = body.get("data")
                        if data is None:
                            raise ExtractionError(
                                f"Voyage multimodal API returned unexpected response: {body}"
                            )

                        _record_voyage_cost(self._model, body)
                        return vectors_in_input_order(
                            [
                                (item.get("index", position), item["embedding"])
                                for position, item in enumerate(data)
                            ],
                            len(texts),
                            provider="Voyage multimodal API",
                        )
            except ExtractionError:
                raise
            except Exception as exc:
                raise ExtractionError(
                    f"Voyage multimodal embedding call failed: {exc}"
                ) from exc
