"""Resolver that scores string similarity with ``rapidfuzz``."""

from collections.abc import Iterable, Mapping

from tree.entities.memory import NodeType

from tree.memory.graph.resolution.base import AbstractResolver
from tree.memory.graph.resolution.types import ResolvedEntity


class FuzzyMatchResolver(AbstractResolver):
    """Return the best-scoring candidate at or above ``threshold``.

    ``threshold`` is between 0 and 1. Without ``rapidfuzz`` the resolver still
    constructs and never matches.
    """

    def __init__(
        self,
        *,
        threshold: float = 0.85,
        scorer_name: str = "token_sort_ratio",
    ) -> None:
        self._threshold = threshold
        self._scorer_name = scorer_name

        try:
            from rapidfuzz import fuzz

            self._fuzz = fuzz
            self._scorer = getattr(fuzz, scorer_name)
            self._is_available = True
        except ImportError:
            self._fuzz = None
            self._scorer = None
            self._is_available = False

    @property
    def is_available(self) -> bool:
        return self._is_available

    def resolve(
        self,
        name: str,
        entity_type: NodeType,
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> ResolvedEntity:
        if not self._is_available or self._scorer is None:
            return self._no_match(name, entity_type)

        normalized_input = self._normalize(name)
        best_candidate: str | None = None
        best_score = 0.0
        for candidate in candidate_names:
            score = self._scorer(normalized_input, self._normalize(candidate)) / 100.0
            if score > best_score and score >= self._threshold:
                best_score = score
                best_candidate = candidate

        if best_candidate is None:
            return self._no_match(name, entity_type)

        return ResolvedEntity(
            original_name=name,
            canonical_name=best_candidate,
            entity_type=entity_type,
            confidence=best_score,
            match_type="fuzzy",
        )
