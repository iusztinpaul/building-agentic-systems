"""Subtypes that Tree adds to the ``object`` node type.

:mod:`tree.entities.ontology` imports this module on its last line, because
the registrations need the ``object`` type to exist.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from tree.entities.ontology import register_node_subtype


class ExternalRef(BaseModel):
    """Pointer to a record that a third-party system owns."""

    system: str = Field(
        description=(
            "Identifier of the external task / project manager "
            "(e.g. 'linear', 'notion', 'todoist', 'github')."
        ),
    )
    id: str = Field(
        description=(
            "Stable identifier the external system uses for this project "
            "(e.g. Linear project UUID, Notion page id, GitHub repo full name)."
        ),
    )
    url: str | None = Field(
        default=None,
        description=(
            "Optional canonical URL pointing at the project in the "
            "external system; surfaced in UIs that want a one-click "
            "jump-out."
        ),
    )


class ProjectExtras(BaseModel):
    """Extra properties of an ``object`` node with the ``project`` subtype.

    The external system owns the rest of the project's state.
    """

    external_ref: ExternalRef | None = Field(
        default=None,
        description=(
            "Lightweight handle to the richly-tracked record in the "
            "user's task / project manager. None for purely internal "
            "projects with no external mirror."
        ),
    )


register_node_subtype(
    "object",
    "task",
    description="Action item or conversational throwaway extracted from a "
    "chunk (e.g. 'ship the demo by Friday'). Default Tree subtype for "
    "anything imperative or todo-shaped.",
)

register_node_subtype(
    "object",
    "topic",
    description="Subject matter discussed in content (e.g. 'distributed "
    "systems', 'macroeconomics'). Used by the chunk-mentions edges so the "
    "graph carries thematic structure on top of named entities.",
)

register_node_subtype(
    "object",
    "project",
    description="Pointer to an externally-tracked project (Linear, Notion, "
    "GitHub, ...). Only carries an ``ExternalRef`` plus the canonical "
    "object properties; the rich state lives in the external system.",
    extra_properties=ProjectExtras,
)
