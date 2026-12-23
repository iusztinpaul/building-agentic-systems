"""The client for a **Modal catalog** LLM."""

import json
import logging
from typing import Any

import openai
from openai import AsyncOpenAI

from tree.config.app_config import ModalLLMModelConfig, app_config
from tree.models.base import BaseLLM
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_catalog import (
    CHAT_RESPONSE_FORMAT,
    MODAL_SERVER_NAME,
    chat_request_knobs,
    empty_answer_details,
    get_llm_entry,
    reasoning_length,
)
from tree.models.modal_server import resolve_server_url, served_model_id
from tree.models.modal_warmup import WarmGate, poll_health
from tree.observability import track, update_current_span

logger = logging.getLogger(__name__)

_CONTENT_EXCERPT = 200


def _knob_kwargs(entry: ModalLLMModelConfig) -> dict[str, Any]:
    """Return the entry's request knobs as ``create(...)`` keywords.

    The OpenAI SDK has no ``chat_template_kwargs`` parameter. It merges
    ``extra_body`` into the top-level request body.
    """

    knobs = chat_request_knobs(entry)
    kwargs: dict[str, Any] = {}
    if "max_tokens" in knobs:
        kwargs["max_tokens"] = knobs["max_tokens"]
    if "chat_template_kwargs" in knobs:
        kwargs["extra_body"] = {"chat_template_kwargs": knobs["chat_template_kwargs"]}
    return kwargs


def _status_code(exc: Exception) -> int | None:
    return exc.status_code if isinstance(exc, openai.APIStatusError) else None


def _record_modal_usage(model: str, response: object) -> None:
    """Record the token usage on the current Opik span.

    The cost is 0 because the model is self-hosted. A response without
    ``usage`` records no token counts, because zeroes would read as a free
    call. ``model`` is the catalog ``repo_id``, which the YAML and the cost
    tables use. A telemetry error never breaks the completion.
    """

    try:
        span: dict[str, Any] = {
            "provider": "modal",
            "model": model,
            "total_cost": 0.0,
        }
        usage = getattr(response, "usage", None)
        if usage is not None:
            span["usage"] = {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
            }
        update_current_span(**span)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik Modal LLM usage recording no-op: %s", exc)


def _content(response: Any) -> str:
    """Return the message content of the first choice.

    Raises:
        ExtractionError: The content is empty. A reasoning model that spent its
            whole budget thinking ends here.
    """

    choices = response.choices or []
    content = choices[0].message.content if choices else None
    if content:
        return content

    choice = choices[0] if choices else None
    message = getattr(choice, "message", None)
    reasoning_chars = reasoning_length(getattr(message, "reasoning_content", None))
    details = empty_answer_details(
        getattr(choice, "finish_reason", None), reasoning_chars
    )
    raise ExtractionError(f"Modal LLM returned an empty response{details}")


def _parsed_object(content: str) -> dict[str, Any]:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ExtractionError(
            f"Modal LLM returned invalid JSON: {content[:_CONTENT_EXCERPT]}"
        ) from exc

    if not isinstance(parsed, dict):
        raise ExtractionError(
            f"Modal LLM returned JSON that is not an object: {type(parsed).__name__}"
        )
    return parsed


class ModalLLM(BaseLLM):
    """LLM served on Modal, on either **Serving path**.

    The constructor makes no network call. It raises on a missing **Proxy
    token**, an unknown model and an embedding model.

    Requests use JSON mode. A strict JSON schema can make a **Dedicated
    endpoint** generate endless digits until the token limit.

    Never log the token, the prompt or the completion. Opik records the prompt
    and the completion when it is configured.
    """

    def __init__(
        self,
        proxy_token: str,
        model: str,
        warmup_deadline_s: float | None = None,
    ) -> None:
        if not proxy_token:
            raise ModelError(
                "Modal proxy token is required. Set MODAL_PROXY_TOKEN_ID and "
                "MODAL_PROXY_TOKEN_SECRET."
            )

        self._proxy_token = proxy_token
        self._entry = get_llm_entry(model)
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

        This method must not call ``self._gate``. The gate holds a lock that is not
        re-entrant, so the call would deadlock.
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

        logger.info(
            "ModalLLM ready: app=%s server=%s served_model=%s url=%s/v1",
            self._entry.app_name,
            MODAL_SERVER_NAME,
            served,
            url,
        )

    @track(type="llm", name="modal-generate-json")
    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        """Run one chat completion and parse it as a JSON object.

        An empty prompt raises before the **Warm gate**, so it never wakes a GPU.
        Returning ``{}`` would look like a successful extraction of nothing.

        Raises:
            ModelError: Waiting cannot fix the failure, such as a wrong **Proxy
                token** or a model that is not deployed.
            ExtractionError: The prompt was empty, the call failed, or the
                completion was not a JSON object. A timeout has no ``status_code``,
                so callers do not treat a slow server as a bad input.
        """

        if not prompt.strip():
            raise ExtractionError("Modal LLM was given an empty prompt")

        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        knobs = _knob_kwargs(self._entry)

        try:
            response = await self._gate.call(
                lambda: self._client.chat.completions.create(  # type: ignore[union-attr]
                    model=self._served_model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0,
                    response_format=CHAT_RESPONSE_FORMAT,  # type: ignore[arg-type]
                    **knobs,
                )
            )
        except ModelError:
            raise
        except openai.APITimeoutError as exc:
            raise ExtractionError(
                f"Modal LLM call timed out after {self._request_timeout_s:g}s "
                "(modal.request_timeout_s) — the server is alive but slow: "
                "lower the entry's max_tokens or raise "
                "TREE_MODAL__REQUEST_TIMEOUT_S",
                status_code=None,
            ) from exc
        except Exception as exc:
            raise ExtractionError(
                f"Modal LLM call failed: {exc}", status_code=_status_code(exc)
            ) from exc

        _record_modal_usage(self._entry.repo_id, response)
        return _parsed_object(_content(response))
