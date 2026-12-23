"""Server lookup and smoke tests for a served **Modal catalog** model.

This module imports the ``modal`` SDK. Do not import it from
:mod:`tree.models.modal_catalog` or at MCP boot.
"""

import json
import logging
import math
from typing import Any

import aiohttp
import modal
from pydantic import BaseModel, Field

from tree.config.app_config import (
    ModalEmbeddingModelConfig,
    ModalLLMModelConfig,
    ModalModelConfig,
    app_config,
)
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_catalog import (
    CHAT_RESPONSE_FORMAT,
    MODAL_SERVER_NAME,
    chat_request_knobs,
    empty_answer_details,
    get_embedding_entry,
    get_llm_entry,
    modal_proxy_bearer,
    prompt_for,
    reasoning_length,
    truncate_embedding,
)
from tree.models.modal_warmup import poll_health

logger = logging.getLogger(__name__)

CITY_FACTS_SCHEMA = {
    "type": "object",
    "properties": {
        "city": {"type": "string"},
        "population": {"type": "integer"},
    },
    "required": ["city", "population"],
    "additionalProperties": False,
}
CHAT_SMOKE_PROMPT = (
    "Reply with JSON facts about Tokyo. Answer with ONE JSON object matching "
    "this JSON Schema: " + json.dumps(CITY_FACTS_SCHEMA, separators=(",", ":"))
)

CHAT_SMOKE_MAX_TOKENS = 256

_CONTENT_EXCERPT = 200

SMOKE_QUERY = "how do I reset my password?"
SMOKE_RELEVANT = "To reset your password, open Settings and choose Reset password."
SMOKE_UNRELATED = "The Eiffel Tower is 330 metres tall."

_NORM_TOLERANCE = 1e-3


class ChatSmokeTestReport(BaseModel):
    url: str = Field(description="Root URL of the served model (no /v1).")
    served_model: str = Field(description="The id discovered from /v1/models.")
    cold_start_seconds: float = Field(description="Seconds until /health was 200.")
    keys: list[str] = Field(
        description="The completion object's keys, sorted — what JSON mode "
        "actually returned."
    )
    follows_prompt_schema: bool = Field(
        description="Did that object match the city_facts shape the PROMPT "
        "asked for? RECORDED, never gated: JSON mode promises an object, "
        "never its keys."
    )
    unauthenticated_status: int = Field(
        description="What /health answers WITHOUT the Proxy token — 401."
    )


class SmokeTestReport(BaseModel):
    url: str = Field(description="Root URL of the served model (no /v1).")
    served_model: str = Field(description="The id discovered from /v1/models.")
    dimensions: int = Field(description="Vector width on the wire.")
    truncated_dimensions: int | None = Field(
        description="Width after client-side truncation, or None when the "
        "entry lists no Matryoshka size below its native width."
    )
    cold_start_seconds: float = Field(description="Seconds until /health was 200.")
    cos_relevant: float
    cos_unrelated: float
    unauthenticated_status: int = Field(
        description="What /health answers WITHOUT the Proxy token — 401."
    )


async def resolve_server_url(entry: ModalModelConfig) -> str:
    """Return the root URL of the Modal app that serves ``entry``, without ``/v1``.

    Modal names the app of a **Dedicated endpoint** ``ep-<endpoint name>`` and
    its server class ``Server``. The App scripts copy both names, so one lookup
    works on either **Serving path**.
    """

    failure = (
        f"Failed to resolve Modal server {entry.app_name}/{MODAL_SERVER_NAME}. "
        "Is the model deployed (a Dedicated endpoint may still be provisioning "
        "— check `modal endpoint list`)? Run: "
        f"make memory-deploy-model MODEL={entry.repo_id}"
    )

    try:
        server = modal.Server.from_name(entry.app_name, MODAL_SERVER_NAME)
        url = await server.get_url.aio()
    except Exception as exc:  # noqa: BLE001
        raise ModelError(failure) from exc

    if not url:
        raise ModelError(failure)
    return url.rstrip("/").removesuffix("/v1").rstrip("/")


async def served_model_id(url: str, bearer: str, default: str) -> str:
    """Return the first model id that ``/v1/models`` lists, or ``default``.

    A **Dedicated endpoint** chooses the name it serves under, and vLLM rejects
    an unknown name. A failed discovery only warns, because a wrong name fails
    on the next request.
    """

    try:
        async with aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {bearer}"}, trust_env=True
        ) as session:
            async with session.get(f"{url}/v1/models") as response:
                if response.status != 200:
                    logger.warning(
                        "GET %s/v1/models answered %d — using %s as the model id.",
                        url,
                        response.status,
                        default,
                    )
                    return default
                payload = await response.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Could not read %s/v1/models (%s) — using %s as the model id.",
            url,
            exc,
            default,
        )
        return default

    served = [item.get("id") for item in payload.get("data", []) if item.get("id")]
    if not served:
        logger.warning(
            "GET %s/v1/models listed no model — using %s as the model id.",
            url,
            default,
        )
        return default
    return served[0]


async def smoke_test(model: str, deadline_s: float | None = None) -> SmokeTestReport:
    """Check one served embedding model end to end.

    A wrong architecture or pooling still returns well-shaped vectors. The test
    therefore checks that a relevant document scores higher than an unrelated
    one, at the native width and at the truncated width.

    Args:
        deadline_s: Seconds to wait for a cold start. ``None`` uses
            ``modal.warmup_deadline_s``. A first deploy that downloads weights
            may need more.

    Raises:
        ModelError: A check failed, or waiting cannot fix the server.
        ExtractionError: The server was unreachable or still cold at the
            deadline.
    """

    entry = get_embedding_entry(model)
    bearer = modal_proxy_bearer()

    url = await resolve_server_url(entry)
    elapsed = await poll_health(
        f"{url}/health",
        {"Authorization": f"Bearer {bearer}"},
        deadline_s=(
            app_config.modal.warmup_deadline_s if deadline_s is None else deadline_s
        ),
    )
    logger.info("health 200 after %.1fs", elapsed)

    served = await served_model_id(url, bearer, entry.repo_id)
    logger.info("served model id: %s", served)

    texts = [
        prompt_for(entry, "query") + SMOKE_QUERY,
        prompt_for(entry, "document") + SMOKE_RELEVANT,
        prompt_for(entry, "document") + SMOKE_UNRELATED,
    ]
    vectors = await _embed(url, bearer, served, texts)

    for vector in vectors:
        if len(vector) != entry.native_dimensions:
            raise ModelError(
                f"expected {entry.native_dimensions} dims, got {len(vector)} — "
                "the Modal catalog's native_dimensions is wrong for this "
                "Serving path, or the served architecture dropped the model's "
                "projection head"
            )
    logger.info("%d embeddings, %d dims", len(vectors), entry.native_dimensions)

    cos_relevant, cos_unrelated = _rank(vectors)
    if cos_relevant <= cos_unrelated:
        raise ModelError(
            f"sanity check failed: cos(query, relevant)={cos_relevant:.2f} <= "
            f"cos(query, unrelated)={cos_unrelated:.2f} — the served "
            "architecture or pooling is probably wrong"
        )
    logger.info(
        "sanity: cos(query, relevant)=%.2f > cos(query, unrelated)=%.2f",
        cos_relevant,
        cos_unrelated,
    )

    truncated_dimensions = _truncation_target(entry)
    if truncated_dimensions is not None:
        _check_truncation(vectors, entry.native_dimensions, truncated_dimensions)

    unauthenticated_status = await _unauthenticated_health_status(url)
    if unauthenticated_status != 401:
        raise ModelError(
            f"unauthenticated /health answered {unauthenticated_status}, "
            "expected 401 — the server is public"
        )
    logger.info("unauthenticated health -> %d", unauthenticated_status)
    logger.info("Smoke test passed")

    return SmokeTestReport(
        url=url,
        served_model=served,
        dimensions=entry.native_dimensions,
        truncated_dimensions=truncated_dimensions,
        cold_start_seconds=elapsed,
        cos_relevant=cos_relevant,
        cos_unrelated=cos_unrelated,
        unauthenticated_status=unauthenticated_status,
    )


async def chat_smoke_test(
    model: str, deadline_s: float | None = None
) -> ChatSmokeTestReport:
    """Check one served LLM end to end.

    The test requires a JSON object, as ``ModalLLM`` does. An object that does
    not follow the schema in the prompt only logs a warning, because JSON mode
    does not promise the keys and no redeploy fixes them.

    Args:
        deadline_s: Seconds to wait for a cold start. ``None`` uses
            ``modal.warmup_deadline_s``.

    Raises:
        ModelError: A check failed, or waiting cannot fix the server.
        ExtractionError: The server was unreachable, did not answer 200, or was
            still cold at the deadline.
    """

    entry = get_llm_entry(model)
    bearer = modal_proxy_bearer()

    url = await resolve_server_url(entry)
    elapsed = await poll_health(
        f"{url}/health",
        {"Authorization": f"Bearer {bearer}"},
        deadline_s=(
            app_config.modal.warmup_deadline_s if deadline_s is None else deadline_s
        ),
    )
    logger.info("health 200 after %.1fs", elapsed)

    served = await served_model_id(url, bearer, entry.repo_id)
    logger.info("served model id: %s", served)

    content = await _chat(url, bearer, served, entry)
    logger.info("chat completion: %s", content)

    parsed = _json_object(content)
    keys = sorted(parsed)
    logger.info("JSON mode honoured: keys=%s", keys)

    mismatch = _prompt_schema_mismatch(parsed)
    if mismatch is not None:
        logger.warning("prompt schema not followed (recorded, not gated): %s", mismatch)

    unauthenticated_status = await _unauthenticated_health_status(url)
    if unauthenticated_status != 401:
        raise ModelError(
            f"unauthenticated /health answered {unauthenticated_status}, "
            "expected 401 — the server is public"
        )
    logger.info("unauthenticated health -> %d", unauthenticated_status)
    logger.info("Smoke test passed")

    return ChatSmokeTestReport(
        url=url,
        served_model=served,
        cold_start_seconds=elapsed,
        keys=keys,
        follows_prompt_schema=mismatch is None,
        unauthenticated_status=unauthenticated_status,
    )


async def _chat(url: str, bearer: str, served: str, entry: ModalLLMModelConfig) -> str:
    """Return the content of one chat completion in JSON mode.

    The default ``max_tokens`` leaves room for a reasoning model to think before
    it answers. A timeout has its own handler because ``str(TimeoutError())`` is
    empty. A server with a reasoning parser returns empty content when the
    thinking uses up the budget.
    """

    knobs = chat_request_knobs(entry)
    body = {
        "model": served,
        "messages": [{"role": "user", "content": CHAT_SMOKE_PROMPT}],
        "max_tokens": CHAT_SMOKE_MAX_TOKENS,
        "temperature": 0,
        "response_format": CHAT_RESPONSE_FORMAT,
    } | knobs
    logger.info(
        "chat knobs: max_tokens=%s chat_template_kwargs=%s",
        body["max_tokens"],
        json.dumps(knobs.get("chat_template_kwargs", {})),
    )
    timeout_s = app_config.modal.request_timeout_s
    try:
        async with aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {bearer}"}, trust_env=True
        ) as session:
            async with session.post(
                f"{url}/v1/chat/completions",
                json=body,
                timeout=aiohttp.ClientTimeout(total=timeout_s),
            ) as response:
                status = response.status
                payload = await response.json() if status == 200 else {}
    except TimeoutError as exc:
        raise ExtractionError(
            f"POST {url}/v1/chat/completions timed out after {timeout_s:g}s "
            "(modal.request_timeout_s)"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise ExtractionError(f"POST {url}/v1/chat/completions failed: {exc}") from exc

    if status != 200:
        raise ExtractionError(
            f"POST {url}/v1/chat/completions answered {status}, expected 200.",
            status_code=status,
        )

    choices = payload.get("choices") or []
    message = choices[0].get("message", {}) if choices else {}
    content = message.get("content")
    if content:
        return content

    reasoning_chars = reasoning_length(message.get("reasoning_content"))
    details = empty_answer_details(
        choices[0].get("finish_reason") if choices else None,
        reasoning_chars,
    )
    if reasoning_chars:
        raise ModelError(
            f"the chat completion carried no content{details} — a thinking "
            "model spent its budget reasoning: set chat_template_kwargs: "
            "{enable_thinking: false} on the entry, or raise its max_tokens"
        )
    raise ModelError(
        f"the chat completion carried no content{details} — the served model "
        "answered with an empty message"
    )


def _json_object(content: str) -> dict[str, Any]:
    excerpt = content[:_CONTENT_EXCERPT]
    try:
        parsed = json.loads(content)
    except ValueError as exc:
        raise ModelError(f"chat completion is not valid JSON: {excerpt!r}") from exc

    if not isinstance(parsed, dict):
        raise ModelError(f"chat completion is not a JSON object: {excerpt!r}")
    return parsed


def _prompt_schema_mismatch(parsed: dict[str, Any]) -> str | None:
    """Return why ``parsed`` does not match :data:`CITY_FACTS_SCHEMA`, or ``None``."""

    expected = {"city", "population"}
    missing = sorted(expected - set(parsed))
    unexpected = sorted(set(parsed) - expected)
    if missing or unexpected:
        return f"missing {missing}, unexpected {unexpected}"

    city, population = parsed["city"], parsed["population"]
    if not isinstance(city, str):
        return (
            f"the completion types 'city' as {type(city).__name__}, expected a string"
        )
    if not isinstance(population, int) or isinstance(population, bool):
        return (
            f"the completion types 'population' as {type(population).__name__}"
            ", expected an integer"
        )
    return None


async def _embed(
    url: str, bearer: str, served: str, texts: list[str]
) -> list[list[float]]:
    """Return one vector of native width per text."""

    body = {"model": served, "input": texts, "encoding_format": "float"}
    try:
        async with aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {bearer}"}, trust_env=True
        ) as session:
            async with session.post(f"{url}/v1/embeddings", json=body) as response:
                status = response.status
                payload = await response.json() if status == 200 else {}
    except Exception as exc:  # noqa: BLE001
        raise ExtractionError(f"POST {url}/v1/embeddings failed: {exc}") from exc

    if status != 200:
        raise ExtractionError(
            f"POST {url}/v1/embeddings answered {status}, expected 200.",
            status_code=status,
        )

    vectors = [item["embedding"] for item in payload.get("data", [])]
    if len(vectors) != len(texts):
        raise ModelError(
            f"expected {len(texts)} embeddings, got {len(vectors)} — the "
            "server dropped or merged inputs"
        )
    return vectors


async def _unauthenticated_health_status(url: str) -> int:
    """Return the status of ``/health`` without a **Proxy token**.

    Modal rejects the request with 401 before a GPU wakes. Any other status means
    that the server is public.
    """

    try:
        async with aiohttp.ClientSession(trust_env=True) as session:
            async with session.get(f"{url}/health") as response:
                return response.status
    except Exception as exc:  # noqa: BLE001
        raise ExtractionError(
            f"Unauthenticated health probe on {url}/health failed: {exc}"
        ) from exc


def _truncation_target(entry: ModalEmbeddingModelConfig) -> int | None:
    """Return the widest Matryoshka size below the native width."""

    smaller = [
        size for size in entry.matryoshka_dimensions if size < entry.native_dimensions
    ]
    return max(smaller) if smaller else None


def _check_truncation(vectors: list[list[float]], native: int, target: int) -> None:
    """Check that the truncated vectors have unit length and keep the ranking.

    The memory stores the truncated vectors.
    """

    truncated = [truncate_embedding(vector, target) for vector in vectors]

    for vector in truncated:
        if len(vector) != target:
            raise ModelError(
                f"expected {target} dims after truncation, got {len(vector)}"
            )
        norm = math.sqrt(sum(value * value for value in vector))
        if abs(norm - 1.0) > _NORM_TOLERANCE:
            raise ModelError(
                f"truncated norm={norm:.3f}, expected 1.0 ± {_NORM_TOLERANCE}"
            )

    logger.info(
        "truncated %d -> %d dims client-side, norm=%.3f",
        native,
        target,
        math.sqrt(sum(value * value for value in truncated[0])),
    )

    cos_relevant, cos_unrelated = _rank(truncated)
    if cos_relevant <= cos_unrelated:
        raise ModelError(
            f"sanity@{target} check failed: cos(query, relevant)="
            f"{cos_relevant:.2f} <= cos(query, unrelated)={cos_unrelated:.2f} — "
            f"the first {target} components do not carry the model's ranking, "
            f"so the {target}-d vector the memory would store is unusable"
        )
    logger.info(
        "sanity@%d: cos(query, relevant)=%.2f > cos(query, unrelated)=%.2f",
        target,
        cos_relevant,
        cos_unrelated,
    )


def _rank(vectors: list[list[float]]) -> tuple[float, float]:
    query, relevant, unrelated = vectors
    return _cosine(query, relevant), _cosine(query, unrelated)


def _cosine(left: list[float], right: list[float]) -> float:
    norm_left = math.sqrt(sum(value * value for value in left))
    norm_right = math.sqrt(sum(value * value for value in right))
    if norm_left == 0.0 or norm_right == 0.0:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    return dot / (norm_left * norm_right)
