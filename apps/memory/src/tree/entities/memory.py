"""The ``memory`` collection: one row model for both memory modes."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from beanie import Document as BeanieDocument
from beanie import PydanticObjectId
from bson.binary import Binary, BinaryVectorDtype
from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator
from pymongo import IndexModel

from tree.config.app_config import MemoryMode, app_config


class NodeType(StrEnum):
    """The node types that code refers to by name.

    ``NODE_REGISTRY`` is the source of truth. The members are written out
    because :mod:`tree.entities.ontology` imports this module, so building
    them from the registry would be an import cycle. A task is an ``object``
    with the ``task`` subtype.
    """

    DOCUMENT = "document"
    CHUNK = "chunk"
    PERSON = "person"
    ORGANIZATION = "organization"
    LOCATION = "location"
    EVENT = "event"
    OBJECT = "object"
    PREFERENCE = "preference"
    FACT = "fact"


class EdgeType(StrEnum):
    """The edge types that code refers to by name.

    ``EDGE_REGISTRY`` is the source of truth. A domain relation such as
    ``has_task`` is a ``related_to`` edge with that ``semantic_type``.
    """

    PART_OF = "part_of"
    NEXT = "next"
    MENTIONS = "mentions"
    REFERENCED = "referenced"
    RELATED_TO = "related_to"
    HAS = "has"
    SAME_AS = "same_as"
    SUPERSEDED_BY = "superseded_by"


class ExtractorInfo(BaseModel):
    """The extractor that produced a row from an LLM emission."""

    name: str = Field(
        description="Extractor identifier — typically the LLM model name (e.g. 'gemini-2.5-pro').",
    )
    version: str = Field(
        description="Pipeline / model version tag (e.g. 'tree-memory-0.1.0').",
    )
    extraction_time_ms: int | None = Field(
        default=None,
        description="Wall-time the LLM call took for this row, in milliseconds. Optional perf metric.",
    )


class ChunkViz(BaseModel):
    """A **Child chunk**'s position on the **Embedding map**.

    ``run_id`` is stored with the coordinates because each **Clustering run**
    fits its own UMAP space. Points from two runs cannot share a map.
    """

    x: float = Field(description="x coordinate in the 2-D Embedding map space.")
    y: float = Field(description="y coordinate in the 2-D Embedding map space.")
    run_id: str = Field(
        description=(
            "The Clustering run that produced these coordinates (the Prefect "
            "flow-run id). Coordinates from an older run are stale."
        ),
    )


def build_node_id(
    user_id: PydanticObjectId,
    node_type: NodeType | str,
    name: str,
) -> str:
    """Return the ``_id`` of a node.

    The user prefix makes it impossible for two tenants to share a row.
    """

    return f"{user_id}:{node_type}:{name}"


def build_rag_row_id(
    user_id: PydanticObjectId,
    row_type: NodeType | str,
    source_uri: str,
    parent_index: int | None = None,
    child_index: int | None = None,
) -> str:
    """Return the ``_id`` of a ``document`` or ``chunk`` row.

    The id uses the position and not the content, so a re-run updates the same
    rows. ``source_uri`` must already be clean. Pass no index for a document,
    ``parent_index`` for a parent chunk, and both for a child chunk.
    """

    if child_index is not None and parent_index is None:
        raise ValueError("child_index requires parent_index")

    row_id = f"{user_id}:{row_type}:{source_uri}"
    if parent_index is not None:
        row_id += f":p{parent_index}"
    if child_index is not None:
        row_id += f":c{child_index}"
    return row_id


def build_edge_id(
    source_node_id: str,
    edge_type: EdgeType | str,
    target_node_id: str,
) -> str:
    """Return the ``_id`` of an edge.

    Both node ids start with the user id, so the edge id is tenant-scoped too.
    """

    return f"{source_node_id}|{edge_type}|{target_node_id}"


MEMORY_COLLECTION = "memory"

RAG_NODE_TYPES: frozenset[str] = frozenset({"document", "chunk"})


STORED_VECTOR_QUERY: dict[str, Any] = {"$type": "binData"}


def to_stored_vector(vector: list[float]) -> Binary:
    """Encode ``vector`` as float32 ``binData``.

    A 1024-dimension vector takes about 4 KB this way and about 13 KB as an
    array of doubles. The Atlas M0 cluster holds 512 MB.
    """

    if len(vector) == 0:
        raise ValueError(
            "cannot store an empty embedding; omit the field instead "
            "(a pending row has no embedding)"
        )
    return Binary.from_vector(vector, BinaryVectorDtype.FLOAT32)


def from_stored_vector(
    value: Binary | bytes | bytearray | memoryview | list[float] | None,
) -> list[float]:
    """Decode a stored ``embedding``. A missing one gives an empty list.

    ``binData`` that is not a float32 vector raises, because iterating it
    yields bytes and not floats. PyMongo returns subtype 0 as plain ``bytes``,
    and :data:`STORED_VECTOR_QUERY` matches that subtype too.
    """

    if value is None:
        return []
    if isinstance(value, (bytes, bytearray, memoryview)) and not isinstance(
        value, Binary
    ):
        raise ValueError(
            "embedding is raw binData (subtype 0), expected a float32 vector "
            "(subtype 9)"
        )
    if not isinstance(value, Binary):
        return [float(x) for x in value]
    if value.subtype != 9:
        raise ValueError(
            f"embedding is a Binary with subtype {value.subtype}, expected the "
            "vector subtype 9"
        )
    decoded = value.as_vector()
    if decoded.dtype != BinaryVectorDtype.FLOAT32:
        raise ValueError(
            f"embedding is a {decoded.dtype.name} vector, expected FLOAT32"
        )
    return [float(x) for x in decoded.data]


ACTIVE_USER_FILTER: dict[str, Any] = {"properties.is_active_user": True}


def memory_indexes(mode: MemoryMode) -> list[IndexModel]:
    """Return the classic indexes of the ``memory`` collection for ``mode``.

    ``tree.memory.rag.indexing.ensure_indexes`` owns the vector and text
    search indexes. A set per mode is safe because a mode switch requires
    dropping the collection.

    ``active_user`` does not start with ``user_id``, because
    :func:`tree.entities.users.select_active_user_ids` reads across tenants.
    ``embedding`` must not get a classic index, as each key would take about
    4 KB.
    """

    indexes = [
        IndexModel(
            [("user_id", 1), ("kind", 1), ("type", 1), ("subtype", 1)],
            name="user_kind_type_subtype",
        ),
        IndexModel(
            [("user_id", 1), ("type", 1), ("name", 1)],
            name="user_type_name",
        ),
    ]
    if mode == "graphrag":
        indexes += [
            IndexModel(
                [("properties.is_active_user", 1)],
                name="active_user",
                partialFilterExpression=ACTIVE_USER_FILTER,
            ),
            IndexModel(
                [("user_id", 1), ("kind", 1), ("source_node_id", 1)],
                name="user_kind_source_node",
            ),
            IndexModel(
                [("user_id", 1), ("kind", 1), ("target_node_id", 1)],
                name="user_kind_target_node",
            ),
        ]
    return indexes


class MemoryEntry(BeanieDocument):
    """One node or edge of the ``memory`` collection.

    ``embedding`` is ``None`` on a row without a vector. ``extractor`` is
    ``None`` on ``document`` and ``chunk`` rows.

    ``user_id`` and ``kind`` are not ``Indexed``, because the compound indexes
    of :func:`memory_indexes` cover them. ``Settings.indexes`` holds the mode
    that was configured at import time. :func:`tree.db.init_mongodb` binds it
    again for the current mode.
    """

    id: str
    user_id: PydanticObjectId
    kind: str
    type: str

    name: str | None = None
    subtype: str | None = None
    properties: dict[str, Any] = Field(default_factory=dict)
    embedding: list[float] | None = None

    parent_id: str | None = Field(
        default=None,
        description=(
            "_id of this row's parent row — the document row for a parent "
            "chunk, the parent chunk row for a child chunk. None elsewhere."
        ),
    )
    chunk_index: int | None = Field(
        default=None,
        description=(
            "0-based position among siblings: parent chunks within their "
            "document, child chunks within their parent. None on non-chunk rows."
        ),
    )

    cluster_id: int | None = Field(
        default=None,
        description=(
            "Memory cluster this child chunk belongs to in the latest "
            "Clustering run. -1 = noise (HDBSCAN placed it in no cluster); "
            "None = never clustered. Child chunk rows only."
        ),
    )
    viz: ChunkViz | None = Field(
        default=None,
        description=(
            "This child chunk's Embedding map coordinates and the Clustering "
            "run that produced them. None until the chunk is clustered. Child "
            "chunk rows only."
        ),
    )

    canonical_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    merged_into: str | None = None
    merged_at: AwareDatetime | None = None

    source_node_id: str | None = None
    source_type: NodeType | None = None
    target_node_id: str | None = None
    target_type: NodeType | None = None
    semantic_type: str | None = None
    sources: list[PydanticObjectId] = Field(default_factory=list)

    created_at: AwareDatetime
    updated_at: AwareDatetime

    description: str | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    extractor: ExtractorInfo | None = None

    @field_validator("valid_from", "valid_until", mode="after")
    @classmethod
    def _require_tz_aware_temporal(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return value
        if value.tzinfo is None:
            raise ValueError(
                "valid_from / valid_until must be timezone-aware (UTC); "
                f"got naive datetime {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _check_type_against_registry(self) -> "MemoryEntry":
        """Reject a type that is not registered for the row's ``kind``.

        The import is local because :mod:`tree.entities.ontology` imports this
        module.
        """

        from tree.entities.ontology import EDGE_REGISTRY, NODE_REGISTRY

        if self.kind == "node":
            if self.type not in NODE_REGISTRY:
                raise ValueError(
                    f"type {self.type!r} is not a registered node type "
                    f"(known: {sorted(NODE_REGISTRY)})"
                )
        elif self.kind == "edge":
            if self.type not in EDGE_REGISTRY:
                raise ValueError(
                    f"type {self.type!r} is not a registered edge type "
                    f"(known: {sorted(EDGE_REGISTRY)})"
                )
        return self

    @model_validator(mode="after")
    def _check_subtype_against_registry(self) -> "MemoryEntry":
        """Reject a subtype outside the closed set of its node type.

        A missing subtype passes here. The envelope validator requires one on the
        nodes that the LLM extracts.
        """

        from tree.entities.ontology import NODE_REGISTRY

        if self.kind != "node":
            return self
        spec = NODE_REGISTRY.get(self.type)
        if spec is None:
            return self
        if spec.subtypes is None:
            return self
        if self.subtype is None:
            return self
        if self.subtype not in spec.subtypes:
            raise ValueError(
                f"subtype {self.subtype!r} not in allowed set "
                f"{sorted(spec.subtypes)} for node type {self.type!r}"
            )
        return self

    @field_validator("embedding", mode="before")
    @classmethod
    def _decode_stored_embedding(cls, value: Any) -> Any:
        if isinstance(value, (bytes, bytearray, memoryview)):
            return from_stored_vector(value)
        return value

    @model_validator(mode="after")
    def _check_cluster_fields_are_child_only(self) -> "MemoryEntry":
        if self.cluster_id is None and self.viz is None:
            return self
        if self.type == "chunk" and self.subtype == "child":
            return self

        populated = [
            name
            for name, value in (("cluster_id", self.cluster_id), ("viz", self.viz))
            if value is not None
        ]
        raise ValueError(
            f"{' and '.join(populated)} may only be set on a child chunk row "
            "(type='chunk', subtype='child') — clustering reads and the "
            f"Embedding map draws child chunks only; got type={self.type!r}, "
            f"subtype={self.subtype!r}"
        )

    @model_validator(mode="after")
    def _check_related_to_semantic(self) -> "MemoryEntry":
        """Enforce the allowed node pairs of every edge.

        The pairs hold parent type names, because an edge row does not store the
        subtypes of its endpoints.
        """

        if self.kind != "edge":
            return self

        from tree.entities.ontology import RELATION_SEMANTICS

        if self.type == "related_to":
            if self.semantic_type is None:
                raise ValueError(
                    "kind='edge' type='related_to' requires a "
                    "non-None 'semantic_type'. Known semantics: "
                    f"{sorted(RELATION_SEMANTICS)}"
                )
            spec = RELATION_SEMANTICS.get(self.semantic_type)
            if spec is None:
                raise ValueError(
                    f"semantic_type {self.semantic_type!r} is not a "
                    f"registered relation semantic. Known: "
                    f"{sorted(RELATION_SEMANTICS)}"
                )
            src = self.source_type.value if self.source_type is not None else None
            tgt = self.target_type.value if self.target_type is not None else None
            if (src, tgt) not in spec.allowed_pairs:
                raise ValueError(
                    f"related_to[semantic_type={self.semantic_type!r}] "
                    f"does not allow pair ({src!r}, {tgt!r}); "
                    f"allowed pairs: {spec.allowed_pairs}"
                )
            return self

        if self.semantic_type is not None:
            raise ValueError(
                f"semantic_type is reserved for type='related_to' edges; "
                f"got type={self.type!r} with "
                f"semantic_type={self.semantic_type!r}"
            )

        from tree.entities.ontology import EDGE_REGISTRY

        spec = EDGE_REGISTRY.get(self.type)
        if spec is None:
            return self
        src = self.source_type.value if self.source_type is not None else None
        tgt = self.target_type.value if self.target_type is not None else None
        if (src, tgt) not in spec.allowed_pairs:
            raise ValueError(
                f"edge type {self.type!r} does not allow pair ({src!r}, "
                f"{tgt!r}); allowed pairs: {spec.allowed_pairs}"
            )
        return self

    class Settings:
        name = MEMORY_COLLECTION
        indexes = memory_indexes(app_config.memory.mode)
