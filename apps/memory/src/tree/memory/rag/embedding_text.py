"""Build the embedding text of a memory row, and embed texts in bounded requests."""

import logging
from typing import Any

from pydantic import BaseModel

from tree.entities.memory import NodeType
from tree.memory.rag.cleaning import strip_invalid_chars
from tree.models.base import BaseEmbeddingModel, EmbeddingRole
from tree.models.exceptions import ExtractionError

logger = logging.getLogger(__name__)

_CHARS_PER_TOKEN: float = 3.0

_CONFIG_REJECTION_THRESHOLD: int = 3


class _RequestRejections(BaseModel):
    """Counts of the inputs that one request has embedded and rejected so far."""

    size: int
    embedded: int = 0
    rejected: int = 0


def estimate_tokens(text: str) -> int:
    """Return a token estimate that is too high on purpose.

    English averages about 4 characters per token. Dividing by 3 keeps a
    request under the provider's token cap.
    """

    if not text:
        return 0
    return max(1, int(len(text) / _CHARS_PER_TOKEN) + 1)


def _chunk_indices_by_caps(
    texts: list[str],
    *,
    max_inputs: int,
    max_total_tokens: int,
    max_input_tokens: int,
) -> list[tuple[int, int]]:
    """Group ``texts`` greedily into contiguous ``(start, end)`` slices under both caps.

    A text above ``max_input_tokens`` counts as ``max_input_tokens`` and still
    goes out, alone if needed. Voyage truncates it. A Modal server rejects it
    with HTTP 400.
    """

    chunks: list[tuple[int, int]] = []
    start = 0
    cur_count = 0
    cur_tokens = 0
    for i, text in enumerate(texts):
        tokens = min(estimate_tokens(text), max_input_tokens)

        would_exceed_count = cur_count + 1 > max_inputs
        would_exceed_tokens = cur_count > 0 and cur_tokens + tokens > max_total_tokens

        if would_exceed_count or would_exceed_tokens:
            chunks.append((start, i))
            start = i
            cur_count = 0
            cur_tokens = 0

        cur_count += 1
        cur_tokens += tokens

    if cur_count > 0:
        chunks.append((start, len(texts)))
    return chunks


async def embed_in_batches(
    texts: list[str],
    embedding_model: BaseEmbeddingModel,
    *,
    input_type: EmbeddingRole | None = None,
    max_inputs: int | None = None,
    max_total_tokens: int | None = None,
    max_input_tokens: int | None = None,
) -> list[list[float]]:
    """Embed ``texts`` in requests bounded by the per-request caps.

    The vectors align with ``texts`` by position. An input that the provider
    rejects gets ``[]``. A cap left ``None`` comes from
    ``app_config.models.embedding_batch``. ``input_type`` is the **Embedding
    role**. Pass ``"document"`` for vectors that are stored.

    Voyage's async Batch API is not used, because its completion window of
    about 12 hours is too slow for dedup inside a flow. The config is imported
    inside the function so that an environment override set after this module
    loads still applies.
    """

    if not texts:
        return []

    from tree.config.app_config import app_config

    batch_cfg = app_config.models.embedding_batch
    max_inputs = batch_cfg.max_inputs if max_inputs is None else max_inputs
    max_total_tokens = (
        batch_cfg.max_total_tokens if max_total_tokens is None else max_total_tokens
    )
    max_input_tokens = (
        batch_cfg.max_input_tokens if max_input_tokens is None else max_input_tokens
    )
    for name, cap in (
        ("max_inputs", max_inputs),
        ("max_total_tokens", max_total_tokens),
        ("max_input_tokens", max_input_tokens),
    ):
        if cap < 1:
            raise ValueError(f"embed_in_batches: {name} must be >= 1, got {cap}")
    chunks = _chunk_indices_by_caps(
        texts,
        max_inputs=max_inputs,
        max_total_tokens=max_total_tokens,
        max_input_tokens=max_input_tokens,
    )

    logger.info(
        "embed_in_batches: %d texts -> %d request(s) "
        "(max_inputs=%d, max_total_tokens=%d)",
        len(texts),
        len(chunks),
        max_inputs,
        max_total_tokens,
    )

    vectors: list[list[float]] = []
    for start, end in chunks:
        vectors.extend(
            await _embed_chunk_resilient(
                embedding_model,
                texts[start:end],
                input_type=input_type,
                rejections=_RequestRejections(size=end - start),
            )
        )
    return vectors


async def _embed_chunk_resilient(
    embedding_model: BaseEmbeddingModel,
    chunk: list[str],
    input_type: EmbeddingRole | None = None,
    rejections: _RequestRejections | None = None,
) -> list[list[float]]:
    """Embed one request and skip the inputs that the provider rejects as content.

    HTTP 400 marks an input that no retry fixes, such as a text over
    ``max_model_len`` on Modal or a lone surrogate. The chunk is bisected to
    find that input, which gets ``[]`` so that the vectors stay aligned. Every
    other error propagates, so that no data is dropped. The check reads
    ``status_code`` because 429 and 5xx messages quote the response body, which
    can contain "400".

    A 400 on every input means a wrong model id or parameter. In a request of
    two or more inputs, the call raises once ``_CONFIG_REJECTION_THRESHOLD``
    inputs (or all of them, if fewer) are rejected before any is embedded.
    Skipping them would cache empty vectors instead of failing the run. The
    threshold also bounds the bisect to about log2(N) + 4 calls. A
    single-input request is always skipped, because one text cannot tell the
    two cases apart.

    The shared ``embedding-requests`` rate limit is taken inside the provider
    clients, so a cache hit here uses no slot.
    """

    if rejections is None:
        rejections = _RequestRejections(size=len(chunk))
    try:
        vectors = await embedding_model.embed(chunk, input_type=input_type)
    except ExtractionError as exc:
        if getattr(exc, "status_code", None) != 400:
            raise
        if len(chunk) <= 1:
            rejections.rejected += 1
            threshold = min(rejections.size, _CONFIG_REJECTION_THRESHOLD)
            if (
                rejections.size >= 2
                and rejections.embedded == 0
                and rejections.rejected >= threshold
            ):
                raise ExtractionError(
                    f"{rejections.rejected} of {rejections.size} inputs of one embed "
                    "request were rejected with HTTP 400 and none embedded — a "
                    "request/configuration error (model id, parameters), not bad "
                    "content, so the whole request fails (inputs logged as skipped "
                    f"above are not skipped). Last error: {exc}"
                ) from exc
            logger.warning("skipping un-embeddable input (HTTP 400): %.120r", chunk[0])
            return [[]]
        mid = len(chunk) // 2
        left = await _embed_chunk_resilient(
            embedding_model, chunk[:mid], input_type=input_type, rejections=rejections
        )
        right = await _embed_chunk_resilient(
            embedding_model, chunk[mid:], input_type=input_type, rejections=rejections
        )
        return left + right
    rejections.embedded += len(chunk)
    return vectors


def node_to_embedding_text(node: dict[str, Any]) -> str:
    """Build the generic embedding text of a node.

    ``_id`` is the last choice for the headline, because its ``"{user_id}:"``
    prefix adds no meaning. ``preference`` and ``fact`` nodes go through
    :func:`entity_embedding_text` instead.
    """

    headline = node.get("name") or node.get("canonical_name") or node.get("_id", "")
    parts = [f"{node.get('type', '')}: {headline}"]
    props = node.get("properties", {})
    for key, value in props.items():
        if value and key != "content":
            parts.append(f"{key}: {value}")
    if props.get("content"):
        parts.append(str(props["content"]))
    return strip_invalid_chars("\n".join(parts))


def entity_embedding_text(node: dict[str, Any]) -> str:
    """Return the text that an entity row is embedded on.

    ``preference`` embeds its statement and ``fact`` embeds its object, because
    supersession compares statement to statement and object to object. A special
    text that is blank after cleaning falls back to
    :func:`node_to_embedding_text`.

    The inline writers and the indexing backfill both use this function. An
    **Embedding reset** is safe only if they embed the same text for the same
    row. Otherwise supersession stops matching without an error.
    ``graph/preference_supersession`` cleans a statement the same way, but it
    skips a blank one instead of falling back.
    """

    properties = node.get("properties") or {}
    node_type = node.get("type")

    if node_type == NodeType.PREFERENCE:
        special = properties.get("statement")
    elif node_type == NodeType.FACT:
        special = properties.get("object")
    else:
        special = None

    if isinstance(special, str):
        cleaned = strip_invalid_chars(special).strip()
        if cleaned:
            return cleaned

    return node_to_embedding_text(node)


_TOP_LEVEL_ONLY_PROPERTIES = frozenset({"aliases", "confidence"})


def prospective_entity_embedding_text(
    *,
    entity_type: NodeType,
    name: str,
    canonical_name: str,
    properties: dict[str, Any],
) -> str:
    """Return the embedding text of an entity that has no row yet.

    It must equal the text that :func:`entity_embedding_text` builds from the
    stored row. ``aliases`` and ``confidence`` are dropped because the stored
    row keeps them outside ``properties``.
    """

    node = {
        "type": entity_type.value,
        "name": name,
        "canonical_name": canonical_name,
        "properties": {
            k: v
            for k, v in (properties or {}).items()
            if k not in _TOP_LEVEL_ONLY_PROPERTIES
        },
    }
    return entity_embedding_text(node)


async def embed_texts(
    texts: list[str],
    embedding_model: BaseEmbeddingModel,
    *,
    input_type: EmbeddingRole | None = None,
    max_inputs: int | None = None,
    max_total_tokens: int | None = None,
    max_input_tokens: int | None = None,
) -> list[list[float]]:
    return await embed_in_batches(
        texts,
        embedding_model,
        input_type=input_type,
        max_inputs=max_inputs,
        max_total_tokens=max_total_tokens,
        max_input_tokens=max_input_tokens,
    )
