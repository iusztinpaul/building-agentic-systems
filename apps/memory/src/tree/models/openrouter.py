"""OpenRouter clients for embeddings and chat completions.

Model ids have the form ``<vendor>/<model>``.

API docs: https://openrouter.ai/docs/api-reference/embeddings
"""

import asyncio
import json
import logging
from typing import Any

import aiohttp
import openai
from openai import AsyncOpenAI

from tree.models.base import (
    BaseEmbeddingModel,
    BaseLLM,
    EmbeddingRole,
    vectors_in_input_order,
)
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.throttle import RATE_LIMIT_BACKOFF_SECONDS, acquire_embedding_slot
from tree.observability import record_embedding_usage, track, update_current_span

logger = logging.getLogger(__name__)

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
_EMBEDDINGS_URL = f"{OPENROUTER_BASE_URL}/embeddings"


def _require_api_key(api_key: str) -> None:
    if not api_key:
        raise ModelError(
            "OpenRouter API key is required. "
            "Set the OPENROUTER_API_KEY environment variable."
        )


def _usage_span(provider_model: str, usage: dict[str, Any]) -> dict[str, Any]:
    """Return the Opik span fields for an OpenRouter ``usage`` object.

    ``usage.cost`` is the billed amount in USD, so no price map is needed.
    """

    return {
        "provider": "openrouter",
        "model": provider_model,
        "total_cost": float(usage.get("cost") or 0.0),
    }


def _record_embedding_cost(model: str, body: dict[str, Any]) -> None:
    """Record usage and cost in Opik. Errors are logged and never raised."""

    try:
        usage = body.get("usage") or {}
        record_embedding_usage(
            provider="openrouter",
            model=model,
            total_tokens=usage.get("total_tokens", usage.get("prompt_tokens")),
            total_cost=_usage_span(model, usage)["total_cost"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik OpenRouter cost recording no-op: %s", exc)


def _error_detail(body: Any) -> Any:
    if isinstance(body, dict):
        return body.get("error", body)
    return body


class OpenRouterEmbeddingModel(BaseEmbeddingModel):
    """Embedding model served through OpenRouter.

    Upstream models without an **Embedding role** ignore ``input_type``.
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        dimensions: int,
        timeout: float = 120.0,
        rate_limit_backoff_seconds: tuple[float, ...] = RATE_LIMIT_BACKOFF_SECONDS,
    ) -> None:
        _require_api_key(api_key)
        self._api_key = api_key
        self._model = model
        self._dimensions = dimensions
        self._timeout = timeout
        self._rate_limit_backoff_seconds = rate_limit_backoff_seconds

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @track(type="llm", name="openrouter-embed")
    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        """Embed ``texts`` and retry HTTP 429 on the backoff schedule.

        Every other HTTP failure raises at once with its ``status_code``.
        """

        if not texts:
            return []

        payload: dict[str, object] = {
            "model": self._model,
            "input": texts,
            "dimensions": self._dimensions,
            "encoding_format": "float",
        }
        if input_type is not None:
            payload["input_type"] = input_type

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        backoff_iter = iter(self._rate_limit_backoff_seconds)
        while True:
            await acquire_embedding_slot()
            try:
                timeout = aiohttp.ClientTimeout(total=self._timeout)
                async with aiohttp.ClientSession(
                    timeout=timeout, trust_env=True
                ) as session:
                    async with session.post(
                        _EMBEDDINGS_URL, json=payload, headers=headers
                    ) as resp:
                        body = await resp.json(content_type=None)

                        if resp.status == 429:
                            detail = _error_detail(body)
                            try:
                                sleep_s = next(backoff_iter)
                            except StopIteration:
                                raise ExtractionError(
                                    "OpenRouter embeddings API error 429: "
                                    f"rate-limit retries exhausted ({detail})",
                                    status_code=resp.status,
                                ) from None
                            logger.warning(
                                "OpenRouter 429 (rate limit); sleeping %.1fs "
                                "before retry. detail=%s",
                                sleep_s,
                                detail,
                            )
                            await asyncio.sleep(sleep_s)
                            continue

                        if resp.status != 200:
                            raise ExtractionError(
                                f"OpenRouter embeddings API error {resp.status}: "
                                f"{_error_detail(body)}",
                                status_code=resp.status,
                            )

                        data = body.get("data") if isinstance(body, dict) else None
                        if data is None:
                            raise ExtractionError(
                                "OpenRouter embeddings API returned unexpected "
                                f"response: {body}"
                            )

                        _record_embedding_cost(self._model, body)
                        return self._checked_vectors(
                            vectors_in_input_order(
                                [
                                    (item.get("index", position), item["embedding"])
                                    for position, item in enumerate(data)
                                ],
                                len(texts),
                                provider="OpenRouter embeddings API",
                            )
                        )
            except ExtractionError:
                raise
            except Exception as exc:
                raise ExtractionError(
                    f"OpenRouter embeddings call failed: {exc}"
                ) from exc

    def _checked_vectors(self, vectors: list[list[float]]) -> list[list[float]]:
        """Raise when a vector is not ``dimensions`` wide.

        Some upstream models ignore ``dimensions``, and their vectors would not
        fit the vector index.
        """

        for vector in vectors:
            if len(vector) != self._dimensions:
                raise ExtractionError(
                    f"{self._model} returned {len(vector)}-d vectors but "
                    f"dimensions is {self._dimensions} — pick a model that "
                    "supports this size or change models.<block>.dimensions."
                )
        return vectors


class OpenRouterLLM(BaseLLM):
    def __init__(self, api_key: str, model: str, timeout: float = 120.0) -> None:
        _require_api_key(api_key)
        self._model = model
        self._client = AsyncOpenAI(
            api_key=api_key, base_url=OPENROUTER_BASE_URL, timeout=timeout
        )

    @track(type="llm", name="openrouter-generate-json")
    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        """Return one JSON-mode completion.

        The ``ExtractionError`` has a ``status_code`` only when the API answered
        with an HTTP error.
        """

        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            status_code = (
                exc.status_code if isinstance(exc, openai.APIStatusError) else None
            )
            raise ExtractionError(
                f"OpenRouter API call failed: {exc}", status_code=status_code
            ) from exc

        self._record_usage(response)

        choices = response.choices or []
        text = choices[0].message.content if choices else None
        if not text:
            raise ExtractionError("OpenRouter returned an empty response")

        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExtractionError(
                f"OpenRouter returned invalid JSON: {text[:200]}"
            ) from exc
        if not isinstance(parsed, dict):
            raise ExtractionError(
                "OpenRouter returned JSON that is not an object: "
                f"{type(parsed).__name__}"
            )
        return parsed

    def _record_usage(self, response: Any) -> None:
        """Record usage and cost in Opik. Errors are logged and never raised."""

        try:
            usage = getattr(response, "usage", None)
            if usage is None:
                update_current_span(**_usage_span(self._model, {}))
                return
            usage_dict = usage.model_dump()
            update_current_span(
                **_usage_span(self._model, usage_dict),
                usage={
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "total_tokens": usage.total_tokens,
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Opik OpenRouter usage recording no-op: %s", exc)
