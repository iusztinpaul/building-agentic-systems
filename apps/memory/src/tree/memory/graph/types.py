"""Types that the extraction pipeline passes between its Prefect tasks.

They are Pydantic models so that Prefect can serialize them and cache on their
content.
"""

from typing import Any

from pydantic import BaseModel, Field

from tree.entities.memory import EdgeType, NodeType
from tree.memory.rag.types import MemoryStructure, ParentChunk
from tree.memory.graph.resolution.types import ResolvedEntity


class ExtractedNode(BaseModel):
    """A node that is not persisted yet."""

    name: str
    type: NodeType
    subtype: str | None = None
    properties: dict[str, Any] = {}
    chunk_id: str = ""


class ExtractedEdge(BaseModel):
    """An edge that is not persisted yet.

    ``source_node_id`` and ``target_node_id`` hold node names, which the
    pipeline maps to ids. ``semantic_type`` is required on ``related_to`` edges
    and ``None`` on every other type.
    """

    source_node_id: str
    source_type: NodeType
    target_node_id: str
    target_type: NodeType
    type: EdgeType
    semantic_type: str | None = None
    properties: dict[str, Any] = {}
    chunk_id: str = ""


class RawRejection(BaseModel):
    """An LLM row that ``_parse_extraction`` dropped, kept for audit.

    ``kind`` is ``node`` or ``edge``.
    """

    kind: str
    reason: str
    raw: dict[str, Any] = Field(default_factory=dict)
    chunk_id: str = ""


class ExtractionResult(BaseModel):
    """Extraction output of one or more chunks."""

    nodes: list[ExtractedNode] = []
    edges: list[ExtractedEdge] = []
    raw_rejections: list[RawRejection] = Field(default_factory=list)

    def merge(self, other: "ExtractionResult") -> "ExtractionResult":
        return ExtractionResult(
            nodes=self.nodes + other.nodes,
            edges=self.edges + other.edges,
            raw_rejections=self.raw_rejections + other.raw_rejections,
        )


class QueryResult(MemoryStructure):
    """Rows returned by a ``graphrag`` memory query."""


class ChunkedDocument(BaseModel):
    """One cleaned document, split into chunks.

    It carries the document fields so that later tasks do not load the
    ``Document`` again. Chunk ids are left out because they derive from
    ``source_uri`` and the chunk's position.
    """

    document_id: str
    source_uri: str
    source_type: str
    title: str | None = None
    date: str | None = None
    reference_uris: list[str] = Field(default_factory=list)
    parents: list[ParentChunk] = Field(default_factory=list)


class RawExtraction(BaseModel):
    """Extraction output of one document, before resolution."""

    document_id: str
    source_uri: str
    chunked: ChunkedDocument
    extracted: ExtractionResult = Field(default_factory=ExtractionResult)


class ResolvedEntityKey(BaseModel):
    """Identifier of one extracted entity across a flow run."""

    document_id: str
    entity_type: NodeType
    name: str

    model_config = {"frozen": True}

    def as_tuple(self) -> tuple[str, NodeType, str]:
        return (self.document_id, self.entity_type, self.name)


class ResolutionOutput(BaseModel):
    """Resolved entities and the lookup tables that ``apply-writes`` needs.

    The ``_by_key`` fields use the keys of :func:`make_entity_key`.
    ``name_to_owner_id`` maps every ``name`` and ``canonical_name`` in the
    graph to the ``_id`` of its node, under the keys of
    :func:`make_type_name_key`. ``candidates_seen_by_type`` is capped at
    ``max_candidates_per_type``. The dedup query and the stored node share the
    vector of the text in ``embeddable_text_by_key``.
    """

    entities: list[tuple[str, NodeType]] = Field(default_factory=list)
    resolved_by_key: dict[str, ResolvedEntity] = Field(default_factory=dict)
    name_to_owner_id: dict[str, str] = Field(default_factory=dict)
    candidates_seen_by_type: dict[str, int] = Field(default_factory=dict)
    embeddable_text_by_key: dict[str, str] = Field(default_factory=dict)


class EmbeddingMap(BaseModel):
    """Vectors keyed by the text that was embedded."""

    vectors: dict[str, list[float]] = Field(default_factory=dict)


class DedupDecision(BaseModel):
    """Dedup decision for one entity.

    ``action`` is ``none``, ``merged``, or ``flagged``.
    """

    action: str = "none"
    matched_node_id: str | None = None
    matched_node_name: str | None = None
    similarity_score: float = 0.0
    match_type: str | None = None


class DedupMap(BaseModel):
    """Dedup decisions under the keys of :func:`make_entity_key`."""

    decisions: dict[str, DedupDecision] = Field(default_factory=dict)


class WriteSummary(BaseModel):
    """Counters of one ``apply-writes`` run."""

    nodes_written: int = 0
    edges_written: int = 0
    nodes_merged: int = 0
    nodes_flagged: int = 0
    same_as_edges_emitted: int = 0
    documents_processed: int = 0


def make_entity_key(document_id: str, entity_type: NodeType, name: str) -> str:
    """Return a string key, which survives Prefect serialization as a dict key."""

    return f"{document_id}|{entity_type.value}|{name}"


def make_type_name_key(entity_type: NodeType, name: str) -> str:
    """Return a key that keeps the same name under two types apart."""

    return f"{entity_type.value}|{name}"
