"""Interface and base class of the resolvers."""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from typing import Protocol, runtime_checkable

from tree.entities.memory import NodeType

from tree.memory.graph.resolution.types import ResolvedEntity, _normalize


@runtime_checkable
class BaseResolver(Protocol):
    def resolve(
        self,
        name: str,
        entity_type: NodeType,
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> ResolvedEntity: ...

    def resolve_batch(
        self,
        entities: Iterable[tuple[str, NodeType]],
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> list[ResolvedEntity]: ...


class AbstractResolver(ABC):
    @staticmethod
    def _normalize(text: str) -> str:
        return _normalize(text)

    @abstractmethod
    def resolve(
        self,
        name: str,
        entity_type: NodeType,
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> ResolvedEntity:
        """Resolve ``name`` against the candidates.

        Without a match, return the result of ``_no_match`` instead of raising.
        """

    def resolve_batch(
        self,
        entities: Iterable[tuple[str, NodeType]],
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> list[ResolvedEntity]:
        """Resolve each entity in order.

        ``candidate_names`` may be a generator, so it is read into a list once.
        """

        candidates = list(candidate_names)
        return [
            self.resolve(name, entity_type, candidates, existing_aliases)
            for name, entity_type in entities
        ]

    def _no_match(self, name: str, entity_type: NodeType) -> ResolvedEntity:
        return ResolvedEntity(
            original_name=name,
            canonical_name=name,
            entity_type=entity_type,
            confidence=0.0,
            match_type="none",
        )
