"""The client for a **Modal catalog** embedding model."""

import asyncio
import logging

import openai
from openai import AsyncOpenAI
from openai.types import CreateEmbeddingResponse

from tree.config.app_config import ModalEmbeddingModelConfig, app_config
from tree.models.base import (
    BaseEmbeddingModel,
    EmbeddingRole,
    vectors_in_input_order,
)
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_catalog import (
    MODAL_SERVER_NAME,
    get_embedding_entry,
    prompt_for,
    truncate_embedding,
)
from tree.models.modal_server import resolve_server_url, served_model_id
from tree.models.modal_warmup import WarmGate, poll_health
from tree.models.throttle import RATE_LIMIT_BACKOFF_SECONDS, acquire_embedding_slot
from tree.observability import record_embedding_usage, track

logger = logging.getLogger(__name__)


def _record_modal_usage(model: str, response: object) -> None:
    """Record the token usage on the current Opik span.

    The cost is 0 because the model is self-hosted. ``model`` is the catalog
    ``repo_id``, which the YAML and the cost tables use. The served id can
    differ from it. A telemetry error never breaks the embed call.
    """

    try:
        usage = getattr(response, "usage", None)
        total_tokens = getattr(usage, "total_tokens", None) if usage else None
        record_embedding_usage(
            provider="modal",
            model=model,
            total_tokens=total_tokens,
            total_cost=0.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik Modal usage recording no-op: %s", exc)


def _effective_dimensions(
    entry: ModalEmbeddingModelConfig, requested: int | None
) -> int:
    if requested is None or requested == entry.native_dimensions:
        return entry.native_dimensions
    if requested in entry.matryoshka_dimensions:
        return requested
    raise ModelError(
        f"{entry.repo_id} cannot produce {requested}-d vectors: native "
        f"{entry.native_dimensions}, matryoshka_dimensions "
        f"{entry.matryoshka_dimensions}. Set models.<block>.dimensions to "
        f"{entry.native_dimensions} or extend the Modal catalog entry."
    )


class ModalEmbeddingModel(BaseEmbeddingModel):
    """Embedding model served on Modal, on either **Serving path**.

    The constructor makes no network call. It raises on a missing **Proxy
    token**, an unknown model and a width that the model cannot produce.
    """

    def __init__(
        self,
        proxy_token: str,
        model: str,
        dimensions: int | None = None,
        warmup_deadline_s: float | None = None,
        rate_limit_backoff_seconds: tuple[float, ...] = RATE_LIMIT_BACKOFF_SECONDS,
    ) -> None:
        if not proxy_token:
            raise ModelError(
                "Modal proxy token is required. Set MODAL_PROXY_TOKEN_ID and "
                "MODAL_PROXY_TOKEN_SECRET."
            )

        self._proxy_token = proxy_token
        self._rate_limit_backoff_seconds = rate_limit_backoff_seconds
        self._entry = get_embedding_entry(model)
        self._dimensions = _effective_dimensions(self._entry, dimensions)
        self._warmup_deadline_s = (
            app_config.modal.warmup_deadline_s
            if warmup_deadline_s is None
            else warmup_deadline_s
        )
        self._request_timeout_s = app_config.modal.request_timeout_s
        self._served_model = self._entry.repo_id
        self._client: AsyncOpenAI | None = None
        self._gate = WarmGate(self._warm, label=self._entry.app_name)

    @property
    def dimensions(self) -> int:
        """Width of the vectors after truncation."""

        return self._dimensions

    @property
    def warm_key(self) -> str:
        """The Modal app name.

        The **Pre-warm** warms each distinct key once.
        """

        return self._entry.app_name

    async def ensure_warm(self) -> None:
        """Wait until the model's Modal server answers.

        The **Pre-warm** calls this method on every model that has it.
        """

        await self._gate.ensure_warm()

    async def _warm(self) -> None:
        """Resolve the server, wait for it, and build the client.

        The attributes are assigned last, so a failure leaves nothing half-built
        and the next call runs the whole sequence again. ``max_retries=0`` leaves
        the retry to the **Warm gate**, which can fix a cold server. The SDK would
        otherwise retry twice without a log line.
        """

        url = await resolve_server_url(self._entry)
        await poll_health(
            f"{url}/health",
            {"Authorization": f"Bearer {self._proxy_token}"},
            deadline_s=self._warmup_deadline_s,
        )
        served = await served_model_id(
            url, self._proxy_token, default=self._entry.repo_id
        )
        client = AsyncOpenAI(
            base_url=f"{url}/v1",
            api_key=self._proxy_token,
            timeout=self._request_timeout_s,
            max_retries=0,
        )

        self._served_model = served
        self._client = client

        truncated = (
            ""
            if self._dimensions == self._entry.native_dimensions
            else " (truncated client-side)"
        )
        logger.info(
            "ModalEmbeddingModel ready: app=%s server=%s served_model=%s "
            "native=%d dimensions=%d%s url=%s/v1",
            self._entry.app_name,
            MODAL_SERVER_NAME,
            served,
            self._entry.native_dimensions,
            self._dimensions,
            truncated,
            url,
        )

    @track(type="llm", name="modal-embed")
    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        """Embed ``texts``, with ``input_type`` applied as a prompt prefix.

        An empty batch returns before the **Warm gate**, so it never wakes a GPU.

        Raises:
            ModelError: Waiting cannot fix the failure, such as a wrong **Proxy
                token** or a model that is not deployed.
            ExtractionError: The call failed. ``status_code`` 400 means that the
                server rejected an input, and callers skip that input. A lone
                surrogate that the SDK cannot encode also gets 400. A timeout has
                no ``status_code``, so callers do not treat a slow server as a bad
                input.
        """

        if not texts:
            return []

        prompt = prompt_for(self._entry, input_type)
        inputs = [prompt + text for text in texts]
        backoff_iter = iter(self._rate_limit_backoff_seconds)
        while True:
            try:
                response = await self._gate.call(lambda: self._request(inputs))
                break
            except openai.RateLimitError as exc:
                try:
                    sleep_s = next(backoff_iter)
                except StopIteration:
                    raise ExtractionError(
                        "Modal embeddings API error 429: rate-limit retries "
                        f"exhausted ({exc})",
                        status_code=429,
                    ) from exc
                logger.warning(
                    "Modal 429 (rate limit); sleeping %.1fs before retry", sleep_s
                )
                await asyncio.sleep(sleep_s)
            except ModelError:
                raise
            except openai.APITimeoutError as exc:
                raise ExtractionError(
                    "Modal embedding call timed out after "
                    f"{self._request_timeout_s:g}s (modal.request_timeout_s) — "
                    "raise TREE_MODAL__REQUEST_TIMEOUT_S",
                    status_code=None,
                ) from exc
            except UnicodeEncodeError as exc:
                raise ExtractionError(
                    f"Embedding call failed: {exc}", status_code=400
                ) from exc
            except openai.APIStatusError as exc:
                raise ExtractionError(
                    f"Embedding call failed: {exc}", status_code=exc.status_code
                ) from exc
            except Exception as exc:
                raise ExtractionError(f"Embedding call failed: {exc}") from exc

        _record_modal_usage(self._entry.repo_id, response)
        return self._checked_vectors(
            vectors_in_input_order(
                [
                    (getattr(item, "index", position), item.embedding)
                    for position, item in enumerate(response.data)
                ],
                len(texts),
                provider=self._entry.repo_id,
            )
        )

    async def _request(self, inputs: list[str]) -> CreateEmbeddingResponse:
        """Send one embeddings request.

        The client and the served id are read at call time, because a re-warm
        replaces both. Errors propagate unchanged for the **Warm gate** to
        classify.
        """

        await acquire_embedding_slot()
        return await self._client.embeddings.create(  # type: ignore[union-attr]
            input=inputs,
            model=self._served_model,
            encoding_format="float",
        )

    def _checked_vectors(self, vectors: list[list[float]]) -> list[list[float]]:
        """Truncate the vectors, and check their width before and after.

        A wrong catalog entry would otherwise write vectors of the wrong width into
        the vector index.
        """

        native = self._entry.native_dimensions
        for vector in vectors:
            if len(vector) != native:
                raise ExtractionError(
                    f"{self._entry.repo_id} returned {len(vector)}-d vectors "
                    f"but its Modal catalog entry says native_dimensions "
                    f"{native} — fix modal.embedding_models (or the Serving "
                    "path dropped the model's projection head). No vector was "
                    "returned."
                )

        if self._dimensions != native:
            vectors = [
                truncate_embedding(vector, self._dimensions) for vector in vectors
            ]

        for vector in vectors:
            if len(vector) != self._dimensions:
                raise ExtractionError(
                    f"{self._entry.repo_id} returned {len(vector)}-d vectors "
                    f"after client-side truncation to {self._dimensions} — no "
                    "vector was returned."
                )
        return vectors
