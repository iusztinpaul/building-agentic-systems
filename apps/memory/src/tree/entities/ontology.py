"""Registry of the node and edge types of the knowledge graph.

A type registered here also needs a member in
:class:`~tree.entities.memory.NodeType` or
:class:`~tree.entities.memory.EdgeType`.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from tree.entities.memory import EdgeType, NodeType


@dataclass(frozen=True)
class NodeTypeSpec:
    """Declarative spec of a node type.

    ``subtypes=None`` accepts any subtype. A set accepts only its members.
    ``llm_extractable=False`` marks a type that only pipeline code creates.
    The extraction prompt uses the docstring and the JSON schema of
    ``properties_schema`` and not ``description``.
    """

    name: str
    properties_schema: type[BaseModel]
    description: str
    subtypes: frozenset[str] | None = None
    llm_extractable: bool = True


@dataclass(frozen=True)
class EdgeTypeSpec:
    """Declarative spec of an edge type.

    ``allowed_pairs`` holds ``(source, target)`` node type names.
    ``llm_extractable=False`` marks an edge that only pipeline code creates.
    """

    name: str
    allowed_pairs: list[tuple[str, str]]
    properties_schema: type[BaseModel] | None = None
    description: str = ""
    llm_extractable: bool = False


@dataclass(frozen=True)
class SubtypeSpec:
    name: str
    description: str
    extra_properties: type[BaseModel] | None = None


@dataclass(frozen=True)
class RelationSemanticSpec:
    """Declarative spec of one ``semantic_type`` of the ``related_to`` edge.

    ``allowed_pairs`` holds ``(source, target)`` parent type names, never
    subtypes. ``description`` goes into the extraction prompt.
    """

    name: str
    allowed_pairs: list[tuple[str, str]] = field(default_factory=list)
    properties_schema: type[BaseModel] | None = None
    description: str = ""


NODE_REGISTRY: dict[str, NodeTypeSpec] = {}
EDGE_REGISTRY: dict[str, EdgeTypeSpec] = {}

SUBTYPE_EXTRAS: dict[tuple[str, str], type[BaseModel]] = {}

RELATION_SEMANTICS: dict[str, RelationSemanticSpec] = {}


def register_node_type(spec: NodeTypeSpec) -> None:
    existing = NODE_REGISTRY.get(spec.name)
    if existing is None:
        NODE_REGISTRY[spec.name] = spec
        return

    if existing == spec:
        return

    raise ValueError(
        "conflicting re-registration for node type "
        f"'{spec.name}': existing spec {existing!r}, new spec {spec!r}"
    )


def register_edge_type(spec: EdgeTypeSpec) -> None:
    existing = EDGE_REGISTRY.get(spec.name)
    if existing is None:
        EDGE_REGISTRY[spec.name] = spec
        return

    if existing == spec:
        return

    raise ValueError(
        "conflicting re-registration for edge type "
        f"'{spec.name}': existing spec {existing!r}, new spec {spec!r}"
    )


def register_node_subtype(
    parent_type: str,
    subtype: str,
    description: str = "",
    extra_properties: type[BaseModel] | None = None,
) -> None:
    """Add ``subtype`` to the closed subtypes of ``parent_type``.

    ``extra_properties`` adds fields to the ``properties_schema`` of the
    parent. ``description`` has no effect.
    """

    parent = NODE_REGISTRY.get(parent_type)
    if parent is None:
        raise ValueError(
            f"cannot register subtype '{subtype}': "
            f"parent node type '{parent_type}' is not registered"
        )
    if parent.subtypes is None:
        raise ValueError(
            f"cannot register subtype '{subtype}' on parent "
            f"'{parent_type}': parent uses freeform subtypes "
            "(subtypes=None); extension semantics don't apply"
        )

    new_subtypes = frozenset(parent.subtypes | {subtype})
    NODE_REGISTRY[parent_type] = dataclasses.replace(parent, subtypes=new_subtypes)

    if extra_properties is not None:
        SUBTYPE_EXTRAS[(parent_type, subtype)] = extra_properties

    _ = description


def register_relation_semantic(spec: RelationSemanticSpec) -> None:
    existing = RELATION_SEMANTICS.get(spec.name)
    if existing is None:
        RELATION_SEMANTICS[spec.name] = spec
        return

    if existing == spec:
        return

    raise ValueError(
        "conflicting re-registration for relation semantic "
        f"'{spec.name}': existing spec {existing!r}, new spec {spec!r}"
    )


class DocumentProperties(BaseModel):
    """A source document (article, video, etc.) ingested into the system."""

    source_type: str = Field(description="Source platform (e.g., substack, youtube)")
    source_uri: str = Field(description="URI of the source document")
    title: str | None = Field(
        default=None,
        description=(
            "Human-readable document title. Prefixed onto every child chunk's "
            "contextual header (ADR-006 decision 4); None when the source "
            "exposes no title."
        ),
    )
    date: str | None = Field(
        default=None, description="Publication date (ISO 8601 format)"
    )


class ChunkProperties(BaseModel):
    """A chunk of text extracted from a document."""

    source_type: str = Field(description="Source platform of the parent document")
    source_uri: str = Field(description="URI of the parent document")
    content: str = Field(description="Text content of the chunk")
    title: str | None = Field(
        default=None,
        description=(
            "Title of the parent document, denormalised onto the chunk (like "
            "source_type / source_uri / date) so the indexing backfill rebuilds "
            "the identical contextual-header embedding text without a join."
        ),
    )
    heading_path: list[str] = Field(
        default_factory=list,
        description=(
            "Markdown heading stack in force at the parent chunk's first token, "
            "outermost first (e.g. ['Memory', 'Parent retrieval']). A child "
            "chunk inherits its parent's path; empty under the fixed_tokens "
            "strategy or before the first heading."
        ),
    )
    date: str | None = Field(
        default=None, description="Publication date of the parent document"
    )


class PersonProperties(BaseModel):
    """An individual person mentioned in or related to the content."""

    aliases: list[str] = Field(
        default_factory=list,
        description="Alternative names, nicknames, or references to this person",
    )
    email: str | None = Field(default=None, description="Email address if known")
    date_of_birth: str | None = Field(
        default=None,
        description="Date of birth in ISO 8601 format (YYYY-MM-DD)",
    )
    nationality: str | None = Field(
        default=None,
        description="Nationality or country of citizenship",
    )
    occupation: str | None = Field(
        default=None,
        description="Primary job, role, or profession",
    )


class OrganizationProperties(BaseModel):
    """An organization (company, nonprofit, government body, etc.)."""

    aliases: list[str] = Field(
        default_factory=list,
        description="Alternative names, acronyms, or trade names for the organization",
    )
    jurisdiction: str | None = Field(
        default=None,
        description=(
            "Legal jurisdiction the organization is registered or operates in "
            "(e.g. 'Delaware, US', 'United Kingdom')"
        ),
    )
    registration_number: str | None = Field(
        default=None,
        description="Government or registry identifier (EIN, company number, etc.)",
    )


class LocationProperties(BaseModel):
    """A geographic or named location."""

    aliases: list[str] = Field(
        default_factory=list,
        description="Alternative names, abbreviations, or translations of the location",
    )
    address: str | None = Field(
        default=None,
        description="Street address or postal form when applicable",
    )
    city: str | None = Field(default=None, description="City the location belongs to")
    country: str | None = Field(
        default=None,
        description="Country the location belongs to (use ISO 3166 short name when known)",
    )
    coordinates: str | None = Field(
        default=None,
        description=(
            "Decimal latitude/longitude pair, e.g. '37.7749,-122.4194'. "
            "Single string keeps the JSON-schema scalar-friendly for the LLM."
        ),
    )


class EventProperties(BaseModel):
    """An event (incident, meeting, transaction, communication, etc.)."""

    aliases: list[str] = Field(
        default_factory=list,
        description="Alternative names or labels for the event",
    )
    date: str | None = Field(
        default=None,
        description="Date the event occurred (ISO 8601 YYYY-MM-DD)",
    )
    time: str | None = Field(
        default=None,
        description="Time the event occurred (HH:MM:SS, UTC unless otherwise stated)",
    )
    duration: str | None = Field(
        default=None,
        description="ISO 8601 duration (e.g. 'PT1H30M' for 1 hour 30 minutes)",
    )
    outcome: str | None = Field(
        default=None,
        description="Short summary of what happened or resulted from the event",
    )


class ObjectProperties(BaseModel):
    """A physical or digital object (vehicle, phone, document, device, etc.)."""

    aliases: list[str] = Field(
        default_factory=list,
        description="Alternative names or labels for the object",
    )
    identifier: str | None = Field(
        default=None,
        description="External identifier (license plate, IMEI, URL, etc.)",
    )
    make: str | None = Field(
        default=None,
        description="Manufacturer or brand of the object",
    )
    model: str | None = Field(
        default=None,
        description="Model name or version of the object",
    )
    serial_number: str | None = Field(
        default=None,
        description="Serial number or other unique-per-instance identifier",
    )


class PreferenceCategory(StrEnum):
    """Closed enum of preference categories (#032).

    Drives the supersession-candidate partition: a new preference only
    competes with prior preferences in the same ``(user_id, category)``
    slice. Adding a new category here is a schema change that requires
    regenerating the ontology prompt snapshot.
    """

    UI = "ui"
    LANGUAGE = "language"
    FOOD = "food"
    COMMUNICATION = "communication"
    WORK_STYLE = "work_style"
    TIME = "time"
    SOCIAL = "social"
    AESTHETIC = "aesthetic"
    OTHER = "other"


class PreferenceProperties(BaseModel):
    """A first-person preference, opinion, or pattern of the user (#032).

    Typed slots so retrieval and review tooling can filter / partition
    preferences (e.g. "show me my UI preferences", "supersede this
    preference if I express a contradictory UI preference").

    Strict-mode policy (per `plan.md:461-465`): preferences attribute
    first-person opinions only. Third-party preferences ("Bob prefers
    vegetarian") are emitted as ``fact`` rows instead — never as
    ``preference`` rows.
    """

    model_config = ConfigDict(populate_by_name=True)

    statement: str = Field(
        description=(
            "Short canonical preference statement, <=80 chars (e.g. "
            "'prefers dark mode'). The deterministic node ``name`` is "
            "derived from this string."
        ),
        max_length=80,
    )
    category: PreferenceCategory = Field(
        description=(
            "Closed-enum category - drives filter queries and the "
            "supersession-candidate partition (a new preference only "
            "competes with prior preferences in the same category)."
        ),
    )
    target: str | None = Field(
        default=None,
        description=(
            "What is preferred - a resolved entity name OR a free string "
            "for abstract concepts (e.g. 'dark mode', 'python', 'sushi')."
        ),
    )
    over: str | None = Field(
        default=None,
        description=(
            "What is dis-preferred when the preference is comparative "
            "(e.g. 'prefers dark mode OVER light mode')."
        ),
    )
    context: str | None = Field(
        default=None,
        description=(
            "When / where the preference applies (replaces graph-edge "
            "scoping). For example 'in editors' or 'at work'."
        ),
    )
    strength: Literal["weak", "moderate", "strong"] = Field(
        default="moderate",
        description=(
            "How strongly the user holds this preference. Drives review "
            "ordering and weights for downstream consumers."
        ),
    )


class SupersededByProperties(BaseModel):
    """Per-edge properties for the bi-temporal ``superseded_by`` edge (#032).

    Resolver-written, never LLM-emitted. The edge points from the NEW
    (winning) row to the OLD (superseded) row. The OLD row's
    ``valid_until`` is set to the same timestamp; the NEW row's
    ``valid_from`` is set to ``superseded_at``. Together those three
    writes form one atomic supersession.

    Generalises to both ``(preference, preference)`` and ``(fact, fact)``
    (same-type only - the spec pins same-type supersession).
    """

    superseded_at: datetime = Field(
        description=(
            "When the supersession was written (UTC, tz-aware). Mirrors "
            "the OLD row's ``valid_until`` and the NEW row's "
            "``valid_from``."
        )
    )
    reason: Literal["contradiction", "stale"] = Field(
        description=(
            "Why the supersession was written. 'contradiction' = the "
            "judge fired on two semantically opposing rows; 'stale' = "
            "explicit operator override (no judge call)."
        )
    )
    judge_confidence: float | None = Field(
        default=None,
        description=(
            "Confidence (0.0-1.0) from the contradiction-judge LLM "
            "call when ``reason == 'contradiction'``; None when reason "
            "is 'stale' or the judge didn't surface a confidence."
        ),
    )

    @field_validator("superseded_at", mode="after")
    @classmethod
    def _require_tz_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError(
                "SupersededByProperties.superseded_at must be tz-aware "
                f"(UTC); got naive {value!r}"
            )
        return value


class FactProperties(BaseModel):
    """A free-form proposition that doesn't fit any typed entity relation.

    Facts (#031) are the LLM extraction escape-hatch for propositions
    whose subject or object doesn't resolve to a POLE+O entity worth
    traversing, OR whose relation doesn't match any registered
    ``related_to`` semantic. They are **island nodes** — the envelope
    validator rejects every edge with a ``fact`` endpoint, so a fact
    has zero edges to or from it. Retrieval is by ``name`` /
    ``subject`` / ``object`` string match or vector similarity only
    (see :class:`tree.memory.graph.kgquery.KGQuery`).

    Bi-temporal columns ``valid_from`` / ``valid_until`` live on
    :class:`tree.entities.memory.MemoryEntry` and are
    populated at extraction time when the LLM emits them. Supersession
    of contradictory facts lands in #032; until then contradictory
    facts coexist and both surface in retrieval.

    The ``object`` field shadows the builtin :class:`object` type, so
    it's stored on the Python class as ``object_`` with a Pydantic
    ``alias="object"`` — the wire / JSON-schema / LLM-prompt key stays
    the plain string ``"object"``. ``populate_by_name=True`` lets
    construction work from either spelling.
    """

    model_config = ConfigDict(populate_by_name=True)

    subject: str = Field(
        description=(
            "The proposition's left side. Free-text OR a resolved entity "
            "name (no inverse lookup — facts are island nodes)."
        )
    )
    predicate: str = Field(
        description=(
            "The relation verb (e.g. 'prefers', 'lives_in', 'speaks'). "
            "If this fits one of the registered ``related_to`` semantics "
            "AND both endpoints resolve as entities, emit a ``related_to`` "
            "edge with that ``semantic_type`` instead."
        )
    )
    object_: str = Field(
        alias="object",
        description=(
            "The proposition's right side. Free-text OR a resolved entity name."
        ),
    )


class MentionsProperties(BaseModel):
    """Per-edge properties for the structural ``mentions`` edge (#029).

    Carried by every ``mentions`` edge from a chunk / document to a
    POLE+O entity. Defaults are deliberately permissive — extraction
    code may write only ``confidence`` or omit the positions entirely.
    """

    confidence: float = Field(
        default=1.0,
        description=(
            "Confidence the mention is a true reference, in [0.0, 1.0]. "
            "Pipeline-generated mentions default to 1.0; downstream "
            "extractors that emit weaker links can lower this."
        ),
    )
    start_pos: int | None = Field(
        default=None,
        description=(
            "Character offset of the mention's start within the chunk's "
            "text, when known. None when the extractor cannot locate the "
            "mention precisely."
        ),
    )
    end_pos: int | None = Field(
        default=None,
        description=(
            "Character offset of the mention's end within the chunk's text, when known."
        ),
    )


class SameAsMatchType(StrEnum):
    EMBEDDING = "embedding"
    FUZZY = "fuzzy"
    BOTH = "both"


class SameAsStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class SameAsProperties(BaseModel):
    """Per-edge properties for the structural ``same_as`` edge (#029).

    Schema mirrors the dict-shaped payload the dedup pipeline (#010)
    and the human-review surface (#014) already write today; pinning
    it as a Pydantic model gives the #030 validator a concrete
    target.
    """

    confidence: float = Field(
        default=1.0,
        description=(
            "Best-scoring similarity (raw cosine for embedding, RapidFuzz "
            "ratio in [0,1] for fuzzy, average of the two for ``both``). "
            "Drives the review-queue sort order."
        ),
    )
    match_type: SameAsMatchType = Field(
        default=SameAsMatchType.EMBEDDING,
        description=(
            "Which dedup branch produced the candidate: embedding-only, "
            "fuzzy-only, or both."
        ),
    )
    status: SameAsStatus = Field(
        default=SameAsStatus.PENDING,
        description=(
            "Review lifecycle. ``pending`` rows show up in the human-review "
            "queue; ``confirmed`` rows have been merged; ``rejected`` rows "
            "are excluded from future dedup passes."
        ),
    )


class _EmploymentRoleDates(BaseModel):
    role: str | None = Field(
        default=None,
        description=(
            "Role or title held during the relationship (e.g. 'senior "
            "engineer', 'board member')."
        ),
    )
    start_date: str | None = Field(
        default=None,
        description=(
            "Start of the relationship in ISO 8601 (YYYY-MM-DD), or None "
            "when the start is unknown / open-ended."
        ),
    )
    end_date: str | None = Field(
        default=None,
        description=(
            "End of the relationship in ISO 8601 (YYYY-MM-DD), or None "
            "when the relationship is ongoing or the end is unknown."
        ),
    )


class MemberOfProperties(_EmploymentRoleDates):
    """Properties for ``related_to + semantic_type=member_of``."""


class EmployedByProperties(_EmploymentRoleDates):
    """Properties for ``related_to + semantic_type=employed_by``."""


class OwnsProperties(BaseModel):
    acquisition_date: str | None = Field(
        default=None,
        description=(
            "Date of ownership acquisition in ISO 8601 (YYYY-MM-DD), or "
            "None when the date is unknown."
        ),
    )


class _DateRangeProperties(BaseModel):
    """Shared shape for ``located_at`` / ``resides_at`` — both carry an
    optional ``from_date`` / ``to_date`` pair."""

    from_date: str | None = Field(
        default=None,
        description=(
            "Start of the period the relation held, in ISO 8601 (YYYY-MM-DD)."
        ),
    )
    to_date: str | None = Field(
        default=None,
        description=(
            "End of the period the relation held, in ISO 8601 "
            "(YYYY-MM-DD), or None when the relation is current / "
            "unknown."
        ),
    )


class LocatedAtProperties(_DateRangeProperties):
    """Properties for ``related_to + semantic_type=located_at``."""


class ResidesAtProperties(_DateRangeProperties):
    """Properties for ``related_to + semantic_type=resides_at``."""


class ParticipatedInProperties(BaseModel):
    role: str | None = Field(
        default=None,
        description=(
            "Role the participant played in the event (e.g. 'speaker', "
            "'attendee', 'organizer')."
        ),
    )


class InvolvedProperties(BaseModel):
    role: str | None = Field(
        default=None,
        description=(
            "Role the object played in the event (e.g. 'weapon', "
            "'evidence', 'collateral')."
        ),
    )


class HasTaskProperties(BaseModel):
    """Properties for the Tree extension ``has_task`` (person → object[task]).

    A ``related_to`` semantic of the POLE+O umbrella. Carries ``status`` so MCP /
    UI consumers can filter ``pending`` vs ``done`` tasks without
    cracking the object subtype.
    """

    status: str | None = Field(
        default=None,
        description=(
            "Lifecycle status of the task — e.g. 'pending', 'in_progress', "
            "'done', 'cancelled'. None means unspecified."
        ),
    )


class ExperiencedByProperties(BaseModel):
    """Properties for the Tree extension ``experienced_by`` (person → event).

    A ``related_to`` semantic of the POLE+O umbrella. The optional ``role`` mirrors
    ``ParticipatedInProperties.role`` for shape-symmetry.
    """

    role: str | None = Field(
        default=None,
        description=(
            "Role the person played in the event (e.g. 'protagonist', "
            "'witness'). None when unspecified."
        ),
    )


class EdgeConstraint(BaseModel):
    source_type: NodeType
    target_type: NodeType
    description: str


register_node_type(
    NodeTypeSpec(
        name="document",
        properties_schema=DocumentProperties,
        description=DocumentProperties.__doc__ or "",
        subtypes=None,
        llm_extractable=False,
    )
)

register_node_type(
    NodeTypeSpec(
        name="chunk",
        properties_schema=ChunkProperties,
        description=ChunkProperties.__doc__ or "",
        subtypes=frozenset({"parent", "child"}),
        llm_extractable=False,
    )
)

register_node_type(
    NodeTypeSpec(
        name="person",
        properties_schema=PersonProperties,
        description=PersonProperties.__doc__ or "",
        subtypes=frozenset({"individual", "alias", "persona"}),
        llm_extractable=True,
    )
)

register_node_type(
    NodeTypeSpec(
        name="organization",
        properties_schema=OrganizationProperties,
        description=OrganizationProperties.__doc__ or "",
        subtypes=frozenset(
            {
                "company",
                "nonprofit",
                "government",
                "educational",
                "political",
                "religious",
                "military",
            }
        ),
        llm_extractable=True,
    )
)

register_node_type(
    NodeTypeSpec(
        name="location",
        properties_schema=LocationProperties,
        description=LocationProperties.__doc__ or "",
        subtypes=frozenset(
            {"address", "city", "region", "country", "landmark", "coordinates"}
        ),
        llm_extractable=True,
    )
)

register_node_type(
    NodeTypeSpec(
        name="event",
        properties_schema=EventProperties,
        description=EventProperties.__doc__ or "",
        subtypes=frozenset(
            {
                "incident",
                "meeting",
                "transaction",
                "communication",
                "travel",
                "employment",
                "observation",
            }
        ),
        llm_extractable=True,
    )
)

register_node_type(
    NodeTypeSpec(
        name="object",
        properties_schema=ObjectProperties,
        description=ObjectProperties.__doc__ or "",
        subtypes=frozenset(
            {"vehicle", "phone", "email", "document", "device", "software"}
        ),
        llm_extractable=True,
    )
)

register_node_type(
    NodeTypeSpec(
        name="preference",
        properties_schema=PreferenceProperties,
        description=PreferenceProperties.__doc__ or "",
        subtypes=None,
        llm_extractable=True,
    )
)

register_node_type(
    NodeTypeSpec(
        name="fact",
        properties_schema=FactProperties,
        description=FactProperties.__doc__ or "",
        subtypes=None,
        llm_extractable=True,
    )
)


register_relation_semantic(
    RelationSemanticSpec(
        name="knows",
        allowed_pairs=[("person", "person")],
        properties_schema=None,
        description="Two persons know each other (acquaintance-grade link).",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="member_of",
        allowed_pairs=[("person", "organization")],
        properties_schema=MemberOfProperties,
        description=(
            "Person is a member of an organization (board, club, team). "
            "Carries role + date range."
        ),
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="employed_by",
        allowed_pairs=[("person", "organization")],
        properties_schema=EmployedByProperties,
        description=(
            "Person is employed by an organization. Carries role + date "
            "range; the canonical Tree subtype for the resulting period "
            "is event/employment."
        ),
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="owns",
        allowed_pairs=[
            ("person", "object"),
            ("organization", "object"),
        ],
        properties_schema=OwnsProperties,
        description="A person or organization owns an object.",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="uses",
        allowed_pairs=[
            ("person", "object"),
            ("organization", "object"),
        ],
        properties_schema=None,
        description="A person or organization uses an object (no transfer of ownership).",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="located_at",
        allowed_pairs=[
            ("object", "location"),
            ("event", "location"),
        ],
        properties_schema=LocatedAtProperties,
        description=(
            "An object or event is located at a place (with optional date "
            "range so the relation can describe historical placement)."
        ),
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="resides_at",
        allowed_pairs=[("person", "location")],
        properties_schema=ResidesAtProperties,
        description="A person resides at a location, with optional date range.",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="headquarters_at",
        allowed_pairs=[("organization", "location")],
        properties_schema=None,
        description="An organization's headquarters is at a location.",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="participated_in",
        allowed_pairs=[
            ("person", "event"),
            ("organization", "event"),
        ],
        properties_schema=ParticipatedInProperties,
        description="A person or organization participated in an event.",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="occurred_at",
        allowed_pairs=[("event", "location")],
        properties_schema=None,
        description="An event occurred at a location (point-in-time anchor).",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="involved",
        allowed_pairs=[("object", "event")],
        properties_schema=InvolvedProperties,
        description="An object was involved in an event (e.g. weapon, evidence).",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="subsidiary_of",
        allowed_pairs=[("organization", "organization")],
        properties_schema=None,
        description="An organization is a subsidiary of another organization.",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="partner_with",
        allowed_pairs=[("organization", "organization")],
        properties_schema=None,
        description="Two organizations are in a partnership relation.",
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="alias_of",
        allowed_pairs=[
            ("person", "person"),
            ("organization", "organization"),
            ("location", "location"),
            ("event", "event"),
            ("object", "object"),
        ],
        properties_schema=None,
        description=(
            "Surface form is an alias for the target. Distinct from "
            "structural ``same_as`` (which is the dedup-confirmed merge "
            "edge) — ``alias_of`` is LLM-extractable narrative."
        ),
    )
)


register_relation_semantic(
    RelationSemanticSpec(
        name="has_task",
        allowed_pairs=[("person", "object")],
        properties_schema=HasTaskProperties,
        description=(
            "Tree extension: a person has a task (object with subtype ``task``)."
        ),
    )
)
register_relation_semantic(
    RelationSemanticSpec(
        name="experienced_by",
        allowed_pairs=[("person", "event")],
        properties_schema=ExperiencedByProperties,
        description=("Tree extension: a person experienced an event."),
    )
)


def _related_to_allowed_pairs() -> list[tuple[str, str]]:
    """Return every pair that a relation semantic allows.

    The semantics must be registered before the ``related_to`` edge.
    """

    pairs: set[tuple[str, str]] = set()
    for spec in RELATION_SEMANTICS.values():
        pairs.update(spec.allowed_pairs)
    return sorted(pairs)


def _pole_o_llm_extractable_for_mentions() -> list[str]:
    """Return the node types that a ``mentions`` edge can target.

    A ``preference`` attaches only to ``person:self``, through the ``has``
    edge. A ``fact`` takes part in no extracted edge.
    """

    out: list[str] = []
    for name in sorted(NODE_REGISTRY):
        spec = NODE_REGISTRY[name]
        if not spec.llm_extractable:
            continue
        if name in {"preference", "fact"}:
            continue
        out.append(name)
    return out


def _pole_o_llm_extractable_for_same_as() -> list[str]:
    """Return the node types that a ``same_as`` edge can join.

    A ``preference`` is included because two preferences can be duplicates.
    """

    out: list[str] = []
    for name in sorted(NODE_REGISTRY):
        spec = NODE_REGISTRY[name]
        if not spec.llm_extractable:
            continue
        if name == "fact":
            continue
        out.append(name)
    return out


register_edge_type(
    EdgeTypeSpec(
        name="part_of",
        allowed_pairs=[("chunk", "document"), ("chunk", "chunk")],
        properties_schema=None,
        description="Chunk belongs to a parent chunk or a document",
        llm_extractable=False,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="next",
        allowed_pairs=[("chunk", "chunk")],
        properties_schema=None,
        description="Sequential ordering between chunks of the same document",
        llm_extractable=False,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="mentions",
        allowed_pairs=[
            (src, tgt)
            for src in ("chunk", "document")
            for tgt in _pole_o_llm_extractable_for_mentions()
        ],
        properties_schema=MentionsProperties,
        description="A chunk or document mentions a POLE+O entity (except preference).",
        llm_extractable=False,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="referenced",
        allowed_pairs=[("document", "document")],
        properties_schema=None,
        description="Document references another document",
        llm_extractable=False,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="related_to",
        allowed_pairs=_related_to_allowed_pairs(),
        properties_schema=None,
        description=(
            "Umbrella edge for the 14 POLE+O domain relations (+ Tree "
            "extensions). Discriminated by ``semantic_type``."
        ),
        llm_extractable=True,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="has",
        allowed_pairs=[
            ("person", "preference"),
            ("person", "object"),
        ],
        properties_schema=None,
        description=(
            "Structural attachment from ``person:self`` to a preference "
            "or a Tree task (object/task). Pipeline-emitted, never "
            "LLM-extractable."
        ),
        llm_extractable=False,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="same_as",
        allowed_pairs=[(t, t) for t in _pole_o_llm_extractable_for_same_as()],
        properties_schema=SameAsProperties,
        description="Two nodes of the same POLE+O type refer to the same real-world entity",
        llm_extractable=False,
    )
)

register_edge_type(
    EdgeTypeSpec(
        name="superseded_by",
        allowed_pairs=[("preference", "preference"), ("fact", "fact")],
        properties_schema=SupersededByProperties,
        description=(
            "Bi-temporal supersession edge. Newer row points at the row "
            "it replaced. Resolver-written; same-type only "
            "(preference->preference or fact->fact)."
        ),
        llm_extractable=False,
    )
)


def _per_type_constraints(name: str) -> list[EdgeConstraint]:
    """Skip a pair whose node type has no :class:`NodeType` member."""

    spec = EDGE_REGISTRY[name]

    constraints: list[EdgeConstraint] = []
    for src, tgt in spec.allowed_pairs:
        try:
            src_enum = NodeType(src)
            tgt_enum = NodeType(tgt)
        except ValueError:
            continue
        constraints.append(
            EdgeConstraint(
                source_type=src_enum,
                target_type=tgt_enum,
                description=spec.description,
            )
        )
    return constraints


NODE_PROPERTIES: dict[NodeType, type[BaseModel]] = {
    NodeType(name): spec.properties_schema for name, spec in NODE_REGISTRY.items()
}

EDGE_CONSTRAINTS: dict[EdgeType, list[EdgeConstraint]] = {
    EdgeType(name): _per_type_constraints(name) for name in EDGE_REGISTRY
}

LLM_EXTRACTABLE_NODE_TYPES: set[NodeType] = {
    NodeType(name) for name, spec in NODE_REGISTRY.items() if spec.llm_extractable
}


def _edge_type_safe(name: str) -> EdgeType | None:
    try:
        return EdgeType(name)
    except ValueError:
        return None


LLM_EXTRACTABLE_EDGE_TYPES: set[EdgeType] = {
    et
    for name, spec in EDGE_REGISTRY.items()
    if spec.llm_extractable and (et := _edge_type_safe(name)) is not None
}

STRUCTURAL_EDGE_TYPES: set[EdgeType] = {
    et
    for name, spec in EDGE_REGISTRY.items()
    if not spec.llm_extractable and (et := _edge_type_safe(name)) is not None
}


def get_ontology_schema() -> dict[str, Any]:
    """Build the ontology section of the extraction prompt.

    The docstrings of the node property classes are part of the prompt. The
    names are sorted so that the prompt is byte-stable. A node type without
    ``subtypes`` accepts any subtype. ``extractor`` is left out of
    ``common_fields`` because the pipeline sets it.
    """

    node_types: dict[str, Any] = {}
    extractable_node_names = sorted(
        name for name, spec in NODE_REGISTRY.items() if spec.llm_extractable
    )
    for name in extractable_node_names:
        spec = NODE_REGISTRY[name]
        schema = spec.properties_schema.model_json_schema()
        node_info: dict[str, Any] = {
            "description": spec.properties_schema.__doc__ or "",
            "properties": schema.get("properties", {}),
            "required": schema.get("required", []),
        }
        if spec.subtypes is not None:
            node_info["subtypes"] = sorted(spec.subtypes)
        node_types[name] = node_info

    edge_types: dict[str, Any] = {}
    extractable_edge_names = sorted(
        name for name, spec in EDGE_REGISTRY.items() if spec.llm_extractable
    )
    for name in extractable_edge_names:
        spec = EDGE_REGISTRY[name]
        edge_info: dict[str, Any] = {
            "description": spec.description,
            "allowed_pairs": [list(pair) for pair in sorted(spec.allowed_pairs)],
        }
        if name == "related_to":
            semantic_types: dict[str, Any] = {}
            for semantic_name in sorted(RELATION_SEMANTICS):
                rs = RELATION_SEMANTICS[semantic_name]
                semantic_info: dict[str, Any] = {
                    "description": rs.description,
                    "allowed_pairs": [list(pair) for pair in sorted(rs.allowed_pairs)],
                }
                if rs.properties_schema is not None:
                    schema = rs.properties_schema.model_json_schema()
                    semantic_info["properties"] = schema.get("properties", {})
                    semantic_info["required"] = schema.get("required", [])
                semantic_types[semantic_name] = semantic_info
            edge_info["semantic_types"] = semantic_types
        edge_types[name] = edge_info

    common_fields = {
        "description": {
            "type": "string",
            "optional": True,
            "description": (
                "Optional human-readable label for the row, surfaced in "
                "UIs and preview prompts."
            ),
        },
        "valid_from": {
            "type": "string",
            "optional": True,
            "description": (
                "ISO 8601 timestamp the row's validity period begins, "
                "or null when unknown."
            ),
        },
        "valid_until": {
            "type": "string",
            "optional": True,
            "description": (
                "ISO 8601 timestamp the row's validity period ends, or "
                "null when the row is still current / unknown."
            ),
        },
    }
    return {
        "node_types": node_types,
        "edge_types": edge_types,
        "common_fields": common_fields,
    }


from tree.entities import ontology_tree_extensions as _tree_extensions  # noqa: E402, F401
