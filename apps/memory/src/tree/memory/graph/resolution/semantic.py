"""Resolver that compares name embeddings."""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Iterable, Mapping

from tree.entities.memory import NodeType
from tree.memory.rag.embedding_text import embed_in_batches
from tree.memory.graph.resolution.base import AbstractResolver
from tree.memory.graph.resolution.types import ResolvedEntity
from tree.models.base import BaseEmbeddingModel


class SemanticMatchResolver(AbstractResolver):
    """Return the candidate with the highest cosine similarity to the name.

    Embeddings are cached per normalized name, and the least recently used
    entry is evicted first. Names are embedded without an **Embedding role**,
    because a comparison between two names is symmetric and the vectors are
    never stored.
    """

    def __init__(
        self,
        embedding_model: BaseEmbeddingModel,
        *,
        threshold: float = 0.80,
        cache_max_size: int = 10_000,
    ) -> None:
        self._embedding_model = embedding_model
        self._threshold = threshold
        self._cache_max_size = cache_max_size
        self._cache: OrderedDict[str, list[float]] = OrderedDict()

    def clear_cache(self) -> None:
        self._cache.clear()

    async def prewarm_cache(self, names: Iterable[str]) -> None:
        """Embed the uncached names in batches and cache them.

        Without this step ``_embed_cached`` sends one request per name. Names that
        are already cached keep their place in the eviction order.
        """

        to_embed: list[str] = []
        seen_keys: set[str] = set()
        for name in names:
            key = self._normalize(name)
            if key in self._cache or key in seen_keys:
                continue
            seen_keys.add(key)
            to_embed.append(name)

        if not to_embed:
            return

        vectors = await embed_in_batches(to_embed, self._embedding_model)
        for name, embedding in zip(to_embed, vectors, strict=True):
            self._cache[self._normalize(name)] = embedding

        while len(self._cache) > self._cache_max_size:
            self._cache.popitem(last=False)

    async def _embed_cached(self, name: str) -> list[float]:
        key = self._normalize(name)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]

        vectors = await self._embedding_model.embed([name])
        embedding = vectors[0]
        self._cache[key] = embedding
        while len(self._cache) > self._cache_max_size:
            self._cache.popitem(last=False)
        return embedding

    @staticmethod
    def _cosine_similarity(a: list[float], b: list[float]) -> float:
        """Return the cosine similarity clamped to ``[0.0, 1.0]``.

        Floating-point error can push the raw value slightly outside the range.
        """

        dot = 0.0
        norm_a = 0.0
        norm_b = 0.0
        for x, y in zip(a, b, strict=True):
            dot += x * y
            norm_a += x * x
            norm_b += y * y
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        score = dot / (math.sqrt(norm_a) * math.sqrt(norm_b))
        if score < 0.0:
            return 0.0
        if score > 1.0:
            return 1.0
        return score

    async def resolve(  # type: ignore[override]
        self,
        name: str,
        entity_type: NodeType,
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> ResolvedEntity:
        candidates = list(candidate_names)
        if not candidates:
            return self._no_match(name, entity_type)

        name_embedding = await self._embed_cached(name)

        best_candidate: str | None = None
        best_score = 0.0
        for candidate in candidates:
            candidate_embedding = await self._embed_cached(candidate)
            score = self._cosine_similarity(name_embedding, candidate_embedding)
            if score >= self._threshold and score > best_score:
                best_score = score
                best_candidate = candidate

        if best_candidate is None:
            return self._no_match(name, entity_type)

        return ResolvedEntity(
            original_name=name,
            canonical_name=best_candidate,
            entity_type=entity_type,
            confidence=best_score,
            match_type="semantic",
        )

    async def resolve_batch(  # type: ignore[override]
        self,
        entities: Iterable[tuple[str, NodeType]],
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> list[ResolvedEntity]:
        """Resolve each entity in order.

        The calls are sequential so that the cache fills in a deterministic
        order.
        """

        candidates = list(candidate_names)
        results: list[ResolvedEntity] = []
        for name, entity_type in entities:
            results.append(
                await self.resolve(name, entity_type, candidates, existing_aliases)
            )
        return results
