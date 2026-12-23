"""Resolver chain that returns the first match."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping

from tree.entities.memory import NodeType
from tree.memory.graph.resolution.alias import AliasMatchResolver
from tree.memory.graph.resolution.exact import ExactMatchResolver
from tree.memory.graph.resolution.fuzzy import FuzzyMatchResolver
from tree.memory.graph.resolution.semantic import SemanticMatchResolver
from tree.memory.graph.resolution.types import ResolutionMatch, ResolvedEntity
from tree.models.base import BaseEmbeddingModel

logger = logging.getLogger(__name__)


class CompositeResolver:
    """Try the alias, exact, fuzzy and semantic resolvers in that order.

    The fuzzy stage needs ``rapidfuzz``, and the semantic stage needs an
    embedding model. A stage without its dependency is skipped.
    """

    def __init__(
        self,
        embedding_model: BaseEmbeddingModel | None = None,
        *,
        fuzzy_threshold: float = 0.85,
        semantic_threshold: float = 0.80,
        type_strict: bool = True,
        embedding_cache_max_size: int = 10_000,
    ) -> None:
        self._type_strict = type_strict
        self._alias = AliasMatchResolver()
        self._exact = ExactMatchResolver()

        fuzzy = FuzzyMatchResolver(threshold=fuzzy_threshold)
        if fuzzy.is_available:
            self._fuzzy: FuzzyMatchResolver | None = fuzzy
        else:
            self._fuzzy = None
            logger.info(
                "rapidfuzz not installed; CompositeResolver will skip the fuzzy stage"
            )

        if embedding_model is not None:
            self._semantic: SemanticMatchResolver | None = SemanticMatchResolver(
                embedding_model,
                threshold=semantic_threshold,
                cache_max_size=embedding_cache_max_size,
            )
        else:
            self._semantic = None

    async def resolve(
        self,
        name: str,
        entity_type: NodeType,
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> ResolvedEntity:
        candidates = list(candidate_names)

        result = self._alias.resolve(name, entity_type, candidates, existing_aliases)
        if result.match_type != "none":
            return result

        result = self._exact.resolve(name, entity_type, candidates, existing_aliases)
        if result.match_type != "none":
            return result

        if self._fuzzy is not None:
            result = self._fuzzy.resolve(
                name, entity_type, candidates, existing_aliases
            )
            if result.match_type != "none":
                return result

        if self._semantic is not None:
            result = await self._semantic.resolve(
                name, entity_type, candidates, existing_aliases
            )
            if result.match_type != "none":
                return result

        return ResolvedEntity(
            original_name=name,
            canonical_name=name,
            entity_type=entity_type,
            confidence=0.0,
            match_type="none",
        )

    async def resolve_batch(
        self,
        entities: Iterable[tuple[str, NodeType]],
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> list[ResolvedEntity]:
        candidates = list(candidate_names)
        results: list[ResolvedEntity] = []
        for name, entity_type in entities:
            results.append(
                await self.resolve(name, entity_type, candidates, existing_aliases)
            )
        return results

    async def resolve_with_types(
        self,
        entities: Iterable[tuple[str, NodeType]],
        existing_entities: Mapping[NodeType, list[str]],
        existing_aliases: Mapping[str, list[str]],
    ) -> list[ResolvedEntity]:
        """Resolve each entity against the existing entities of its own type.

        A person named "Alice" then never matches a task named "Alice". With
        ``type_strict=False`` the candidates of every type are combined.

        All names are embedded up front in batches. Otherwise the semantic stage
        would send one request per name.
        """

        entity_list = list(entities)

        if self._semantic is not None:
            prewarm_names: list[str] = [name for name, _ in entity_list]
            for bucket in existing_entities.values():
                prewarm_names.extend(bucket)
            await self._semantic.prewarm_cache(prewarm_names)

        results: list[ResolvedEntity] = []
        for name, entity_type in entity_list:
            if self._type_strict:
                type_candidates = list(existing_entities.get(entity_type, []))
            else:
                seen: set[str] = set()
                type_candidates = []
                for bucket in existing_entities.values():
                    for candidate in bucket:
                        if candidate not in seen:
                            seen.add(candidate)
                            type_candidates.append(candidate)
            results.append(
                await self.resolve(
                    name,
                    entity_type,
                    type_candidates,
                    existing_aliases,
                )
            )
        return results

    def find_matches(
        self,
        name: str,
        entity_type: NodeType,
        top_k: int = 5,
    ) -> list[ResolutionMatch]:
        raise NotImplementedError("Reserved for future review tooling — see RESOLUTION_MODULE.md §7.4")
