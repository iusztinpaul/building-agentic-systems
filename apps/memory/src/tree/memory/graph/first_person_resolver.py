"""Redirect extracted persons that match the active user to ``person:self``.

The user has exactly one person row. Without the redirect, an extracted
``person:paul`` would become a second row for the user Paul.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from tree.entities.memory import NodeType

if TYPE_CHECKING:
    from tree.entities.users import User
    from tree.memory.graph.types import ExtractedNode

logger = logging.getLogger(__name__)


def _user_known_aliases(user: User) -> set[str]:
    attributes = user.attributes or {}
    aliases: set[str] = set()

    name = attributes.get("name")
    if isinstance(name, str) and name.strip():
        aliases.add(name.strip().lower())

    for alias in attributes.get("aliases", []) or []:
        if isinstance(alias, str) and alias.strip():
            aliases.add(alias.strip().lower())

    identifier = getattr(user, "identifier", None)
    if isinstance(identifier, str) and identifier.strip():
        aliases.add(identifier.strip().lower())

    return aliases


def redirect_first_person(
    nodes: list[ExtractedNode],
    user: User,
) -> list[ExtractedNode]:
    """Rename every person that matches a known name of ``user`` to ``self``.

    The nodes are changed in place. The match ignores case. The original name
    is kept in ``properties.aliases``.
    """

    aliases = _user_known_aliases(user)
    if not aliases:
        return nodes

    redirected = 0
    for node in nodes:
        if node.type != NodeType.PERSON:
            continue
        if node.name == "self":
            continue

        node_aliases_raw = node.properties.get("aliases", []) or []
        node_aliases = {
            a.strip().lower()
            for a in node_aliases_raw
            if isinstance(a, str) and a.strip()
        }
        candidates = {node.name.strip().lower(), *node_aliases}

        if candidates & aliases:
            original_name = node.name
            existing_aliases = list(node_aliases_raw)
            if original_name and original_name not in existing_aliases:
                existing_aliases.append(original_name)
            node.properties["aliases"] = existing_aliases
            node.name = "self"
            redirected += 1
            logger.info(
                "first_person_resolver: redirected person %r to 'self' for user_id=%s",
                original_name,
                user.id,
            )

    if redirected:
        logger.info(
            "first_person_resolver: redirected %d person node(s) to 'self' for user_id=%s",
            redirected,
            user.id,
        )
    return nodes
