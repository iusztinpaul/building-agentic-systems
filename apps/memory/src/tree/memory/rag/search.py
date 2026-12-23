"""Hybrid search over the ``memory`` collection, for both **Memory mode**s.

A **Parent chunk** is never a hit. It has no vector, and the text leg excludes it
here so that no caller can forget to.

``$vectorSearch`` filters only on the paths that the index declares as filters,
and it cannot filter on ``null``.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from typing import Any

from beanie import PydanticObjectId
from bson import ObjectId

from tree.config.app_config import app_config
from tree.memory.rag.indexing import (
    TEXT_INDEX_FILTER_PATHS,
    TEXT_INDEX_TEXT_PATHS,
    TEXT_SEARCH_INDEX_NAME,
    VECTOR_INDEX_NAME,
    index_entry_is_queryable,
)
from tree.memory.rag.types import HybridSearchResult, ScoredHit, SearchMode
from tree.models.base import BaseEmbeddingModel
from tree.observability import track

logger = logging.getLogger(__name__)

_PARENT_ROW: dict[str, Any] = {"type": "chunk", "subtype": "parent"}

TOKEN_PATTERN: re.Pattern[str] = re.compile(r"\w+(?:\.\w+)*")

_LUCENE_ENGLISH_STOP_WORDS = frozenset(
    "a an and are as at be but by for if in into is it no not of on or such "
    "that the their then there these they this to was will with".split()
)

STOP_WORDS: frozenset[str] = _LUCENE_ENGLISH_STOP_WORDS | frozenset(
    "i me my myself we our ours ourselves you your yours yourself yourselves "
    "he him his himself she her hers herself its itself them theirs themselves "
    "what which who whom whose those am were been being have has had having "
    "do does did doing because until while about against between through "
    "during before after above below from up down out off over under again "
    "further once here when where why how all any both each few more most "
    "other some nor only own same so than too very s t can just don should "
    "now d ll m o re ve y ain aren couldn didn doesn hadn hasn haven isn ma "
    "mightn mustn needn shan shouldn wasn weren won wouldn could would might "
    "must shall".split()
)


_MAX_QUERY_TERMS = 64


class SearchUnavailableError(RuntimeError):
    """Both search legs are unavailable, so there is no hit list to report."""


@track(name="hybrid_search")
async def hybrid_search(
    collection: Any,
    query: str,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId,
    *,
    limit: int,
    node_filter: dict[str, Any],
) -> HybridSearchResult:
    """Search by vector and by text, and fuse the hits with reciprocal rank fusion.

    ``node_filter`` and ``user_id`` apply to both legs, because a filter on one
    leg would let the other bring the excluded rows back through fusion.

    A leg returns ``None`` when it is unavailable and ``[]`` when it ran and
    matched nothing. That difference decides the **Search mode**.

    Raises:
        SearchUnavailableError: both legs are unavailable. An empty result would
            read as "nothing matches".
    """

    vector_results = await _vector_search(
        collection,
        query,
        embedding_model,
        user_id=user_id,
        limit=limit,
        node_filter=node_filter,
    )
    text_results = await _text_search(
        collection, query, user_id=user_id, limit=limit, node_filter=node_filter
    )

    if vector_results is None and text_results is None:
        raise SearchUnavailableError("vector and text search are both unavailable")

    search_mode: SearchMode = "hybrid"
    if vector_results is None:
        search_mode = "text_only"
    elif text_results is None:
        search_mode = "vector_only"

    fused = _rrf_fuse(
        vector_results or [], text_results or [], k=app_config.query.rrf_k
    )
    ranked = sorted(fused.values(), key=lambda item: item["score"], reverse=True)

    return HybridSearchResult(
        hits=[
            ScoredHit(doc=item["doc"], score=item["score"]) for item in ranked[:limit]
        ],
        search_mode=search_mode,
    )


@track(name="_vector_search")
async def _vector_search(
    collection: Any,
    query: str,
    embedding_model: BaseEmbeddingModel,
    *,
    user_id: PydanticObjectId,
    limit: int,
    node_filter: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Run the vector leg, and return ``None`` when it is unavailable.

    The timeout on the query embedding keeps the whole query inside Horizon's
    170 s request limit. The local mongot answers ``[]`` for a missing index
    instead of an error, so an empty answer is checked against the index state.
    """

    try:
        vectors = await asyncio.wait_for(
            embedding_model.embed([query], input_type="query"),
            timeout=app_config.query.embedding_timeout_seconds,
        )
        query_vector = vectors[0]
    except Exception:
        logger.warning(
            "Query embedding unavailable; the query runs text-only", exc_info=True
        )
        return None

    pipeline = [
        {
            "$vectorSearch": {
                "index": VECTOR_INDEX_NAME,
                "path": "embedding",
                "queryVector": query_vector,
                "numCandidates": limit * 10,
                "limit": limit,
                "filter": {**node_filter, "user_id": user_id, "kind": "node"},
            }
        },
        {"$addFields": {"_search_score": {"$meta": "vectorSearchScore"}}},
    ]

    try:
        cursor = await collection.aggregate(pipeline)
        results = []
        async for doc in cursor:
            results.append(doc)
    except Exception:
        logger.warning(
            "Vector search unavailable; the query runs text-only", exc_info=True
        )
        return None

    if not results:
        queryable = await _search_index_is_queryable(
            collection, VECTOR_INDEX_NAME, fallback_mode="text_only"
        )
        return [] if queryable else None

    return _gate_vector_candidates(results)


def _gate_vector_candidates(
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Drop the candidates that score below ``query.min_vector_score``.

    The bar is on ``vectorSearchScore``, which Atlas normalises to
    ``(1 + cos) / 2``. A leg that loses every candidate here returns ``[]``, so
    the **Search mode** stays ``hybrid``. The logged ``top`` is the best score
    before the gate, which shows whether the bar is too high.
    """

    threshold = app_config.query.min_vector_score
    kept = [doc for doc in candidates if doc["_search_score"] >= threshold]
    logger.info(
        "vector search: %d candidate(s), %d kept at min_vector_score=%.2f (top=%.3f)",
        len(candidates),
        len(kept),
        threshold,
        max(doc["_search_score"] for doc in candidates),
    )
    return kept


async def _search_index_is_queryable(
    collection: Any, index_name: str, *, fallback_mode: SearchMode
) -> bool:
    """Tell an empty search result from an index that is missing or unfinished.

    Call it only for an empty leg, because it costs one extra command. A state
    that cannot be determined counts as available, so that it does not turn
    every empty leg into a degraded query. That covers a probe that raises, and
    an entry for which :func:`index_entry_is_queryable` returns ``None``.
    ``fallback_mode`` only names the outcome in the warnings.
    """

    try:
        cursor = await collection.list_search_indexes(index_name)
        entries = await cursor.to_list()
    except Exception:
        logger.warning(
            "Could not probe search index '%s'; reading its empty leg as a real "
            "empty result instead of falling back to %s",
            index_name,
            fallback_mode,
            exc_info=True,
        )
        return True

    if not entries:
        logger.warning(
            "Search unavailable: search index '%s' absent; the query runs %s",
            index_name,
            fallback_mode,
        )
        return False

    entry = entries[0]
    if index_entry_is_queryable(entry) is False:
        logger.warning(
            "Search unavailable: search index '%s' is not queryable "
            "(status=%s, queryable=%s); the query runs %s",
            index_name,
            entry.get("status"),
            entry.get("queryable"),
            fallback_mode,
        )
        return False

    return True


def query_terms(query: str) -> list[str]:
    """Return the distinct content terms of ``query``, in order.

    Their count is M of the **Minimum match ratio**. Terms are deduplicated
    before stemming, so ``agent`` and ``agents`` are two terms.

    A term keeps a ``.`` between two word runs, because the ``lucene.english``
    analyzer of the **Text search index** keeps ``4.1`` whole. Splitting it
    would add terms that the index does not hold. The stop words are a superset
    of Lucene's English ones. A word that the analyzer drops can never match, so
    counting it would raise M.

    mongot rejects a query above 1024 clauses, and each term is one clause per
    text path. ``_MAX_QUERY_TERMS`` keeps a query at a quarter of that limit.
    """

    terms = (t for t in TOKEN_PATTERN.findall(query.lower()) if t not in STOP_WORDS)
    return list(dict.fromkeys(terms))[:_MAX_QUERY_TERMS]


def min_should_match(term_count: int, ratio: float) -> int:
    """Return K, the number of query terms that a row must contain.

    Atlas rejects a value above the number of ``should`` clauses. The product is
    rounded first because floats can overshoot, as in
    ``0.28 * 25 == 7.000000000000001``.
    """

    if term_count == 0:
        return 0
    return min(term_count, max(1, math.ceil(round(ratio * term_count, 9))))


async def _text_search(
    collection: Any,
    query: str,
    *,
    user_id: PydanticObjectId,
    limit: int,
    node_filter: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Run the text leg, and return ``None`` when it is unavailable.

    A row is a candidate when it contains K of the query's M terms, as set by the
    **Minimum match ratio**. Each term is one clause over all text paths, so that
    ``minimumShouldMatch`` counts terms and not paths. A query of stop words
    returns ``[]`` without a search, because Atlas rejects an empty ``should``.
    There is no bar on ``searchScore``, because it grows with repetition and not
    with word overlap.

    ``user_id`` stays a separate clause, so that a ``node_filter`` naming
    ``user_id`` cannot swap in another tenant. An empty answer is checked against
    the index state, as in :func:`_vector_search`.
    """

    _check_text_node_filter(node_filter)
    terms = query_terms(query)
    if not terms:
        _log_text_leg(0, 0, 0)
        return []
    k = min_should_match(len(terms), app_config.query.text_min_match_ratio)

    filters = [
        _equals("user_id", user_id),
        _equals("kind", "node"),
        *(_equals(path, value) for path, value in node_filter.items()),
    ]
    pipeline = [
        {
            "$search": {
                "index": TEXT_SEARCH_INDEX_NAME,
                "compound": {
                    "filter": filters,
                    "mustNot": [
                        {
                            "compound": {
                                "must": [
                                    _equals(path, value)
                                    for path, value in _PARENT_ROW.items()
                                ]
                            }
                        }
                    ],
                    "should": [
                        {"text": {"query": term, "path": list(TEXT_INDEX_TEXT_PATHS)}}
                        for term in terms
                    ],
                    "minimumShouldMatch": k,
                },
            }
        },
        {"$addFields": {"_search_score": {"$meta": "searchScore"}}},
        {"$limit": limit},
    ]

    try:
        cursor = await collection.aggregate(pipeline)
        results = []
        async for doc in cursor:
            results.append(doc)
    except Exception:
        logger.warning(
            "Text search unavailable; the query runs vector-only", exc_info=True
        )
        return None

    _log_text_leg(len(results), len(terms), k)
    if not results:
        queryable = await _search_index_is_queryable(
            collection, TEXT_SEARCH_INDEX_NAME, fallback_mode="vector_only"
        )
        return [] if queryable else None
    return results


def _check_text_node_filter(node_filter: dict[str, Any]) -> None:
    """Raise ``ValueError`` for a ``node_filter`` that the text index cannot serve.

    The caller runs this outside its ``try``, so that a programming error does
    not read as an unavailable leg.
    """

    for key, value in node_filter.items():
        if key not in TEXT_INDEX_FILTER_PATHS:
            raise ValueError(
                f"node_filter key {key!r} is not a {TEXT_SEARCH_INDEX_NAME} filter "
                f"path ({', '.join(TEXT_INDEX_FILTER_PATHS)})"
            )
        if not isinstance(value, str | ObjectId):
            raise ValueError(
                f"node_filter value for {key!r} must be a str or ObjectId, "
                f"got {value!r}"
            )


def _equals(path: str, value: Any) -> dict[str, Any]:
    return {"equals": {"path": path, "value": value}}


def _log_text_leg(candidates: int, term_count: int, k: int) -> None:
    logger.info(
        "text search: %d candidate(s), %d query term(s), min_should_match=%d",
        candidates,
        term_count,
        k,
    )


def _rrf_fuse(
    vector_results: list[dict[str, Any]],
    text_results: list[dict[str, Any]],
    *,
    k: int = 60,
) -> dict[Any, dict[str, Any]]:
    """Merge both ranked lists with reciprocal rank fusion, keyed by ``_id``."""

    fused: dict[Any, dict[str, Any]] = {}

    for rank, doc in enumerate(vector_results):
        doc_id = doc["_id"]
        if doc_id not in fused:
            fused[doc_id] = {"doc": doc, "score": 0.0}
        fused[doc_id]["score"] += 1.0 / (k + rank + 1)

    for rank, doc in enumerate(text_results):
        doc_id = doc["_id"]
        if doc_id not in fused:
            fused[doc_id] = {"doc": doc, "score": 0.0}
        fused[doc_id]["score"] += 1.0 / (k + rank + 1)

    return fused
