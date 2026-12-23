"""Resolver that matches a name against known aliases.

It runs first in the chain because an alias records a confirmed identity.
"""

from collections.abc import Iterable, Mapping

from tree.entities.memory import NodeType

from tree.memory.graph.resolution.base import AbstractResolver
from tree.memory.graph.resolution.types import ResolvedEntity


class AliasMatchResolver(AbstractResolver):
    def resolve(
        self,
        name: str,
        entity_type: NodeType,
        candidate_names: Iterable[str],
        existing_aliases: Mapping[str, list[str]] | None = None,
    ) -> ResolvedEntity:
        if not existing_aliases:
            return self._no_match(name, entity_type)

        normalized = self._normalize(name)
        for canonical, aliases in existing_aliases.items():
            for alias in aliases:
                if self._normalize(alias) == normalized:
                    return ResolvedEntity(
                        original_name=name,
                        canonical_name=canonical,
                        entity_type=entity_type,
                        confidence=1.0,
                        match_type="alias",
                    )

        return self._no_match(name, entity_type)
