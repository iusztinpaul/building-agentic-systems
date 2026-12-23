"""Shapes that the RAG layer passes between its stages and returns to callers."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ChildChunk(BaseModel):
    """A **Child chunk** before it is stored. Its headings are those of its parent."""

    index: int = Field(
        description="0-based position among the siblings of ONE parent chunk."
    )
    content: str = Field(
        description="Raw child text — always a substring of the parent's content."
    )


class ParentChunk(BaseModel):
    """A **Parent chunk** before it is stored.

    ``children`` come from splitting this chunk's ``content`` again, so a child
    never crosses a parent boundary.
    """

    index: int = Field(description="0-based position of this parent in the document.")
    content: str = Field(description="Raw parent text.")
    heading_path: list[str] = Field(
        default_factory=list,
        description=(
            "Markdown heading stack in force at this parent's first token, "
            "outermost first (e.g. ['Memory', 'Parent retrieval']). Always "
            "empty under the fixed_tokens strategy."
        ),
    )
    children: list[ChildChunk] = Field(
        default_factory=list,
        description="The child chunks this parent was split into, in order.",
    )


class ScoredHit(BaseModel):
    """One fused hit of :func:`tree.memory.rag.search.hybrid_search`.

    ``score`` is a reciprocal rank fusion score, not a similarity. It is small
    (about 0.03 for a top hit at ``k=60``) and comparable only within one query.
    """

    doc: dict[str, Any] = Field(description="The raw ``memory`` row that matched.")
    score: float = Field(description="Fused RRF score; higher is better.")


SearchMode = Literal["hybrid", "text_only", "vector_only"]


class HybridSearchResult(BaseModel):
    """Fused hits plus the **Search mode**, which reveals a degraded result."""

    hits: list[ScoredHit] = Field(
        default_factory=list, description="Fused hits, best score first."
    )
    search_mode: SearchMode = Field(
        default="hybrid",
        description=(
            "Which legs answered: ``hybrid`` = both ran, ``text_only`` = the "
            "vector leg was unavailable, ``vector_only`` = the text leg was "
            "unavailable."
        ),
    )


class DocumentMeta(BaseModel):
    """Metadata of the document that owns a retrieved parent.

    It is read from the ``document`` row, because the copy on a chunk row can be
    stale.
    """

    document_id: str = Field(description="``_id`` of the ``document`` row.")
    title: str | None = Field(default=None, description="Document title, if known.")
    source_type: str | None = Field(
        default=None, description="e.g. ``substack``, ``youtube``, ``file``."
    )
    source_uri: str | None = Field(
        default=None, description="Canonical URI the document was ingested from."
    )
    date: str | None = Field(
        default=None, description="Publication date as stored on the document row."
    )


class MatchedChild(BaseModel):
    """One **Child chunk** that matched the query and shows why its parent ranked."""

    child_id: str = Field(description="``_id`` of the child-chunk row.")
    chunk_index: int | None = Field(
        default=None, description="Position of the child among its parent's children."
    )
    content: str = Field(description="Raw child text (``properties.content``).")
    score: float = Field(description="The child's fused RRF score.")


class RetrievedParent(BaseModel):
    """One **Parent chunk** returned by **Parent-document retrieval**."""

    parent_id: str = Field(description="``_id`` of the parent-chunk row.")
    chunk_index: int | None = Field(
        default=None, description="Position of the parent in its document."
    )
    heading_path: list[str] = Field(
        default_factory=list,
        description="Markdown heading stack at the parent's start, outermost first.",
    )
    content: str = Field(description="Full parent text — the retrieval unit.")
    score: float = Field(
        description="Best fused score among ``matched_children`` — the rank key."
    )
    document: DocumentMeta = Field(description="Metadata of the owning document.")
    matched_children: list[MatchedChild] = Field(
        default_factory=list, description="Every matched child, best score first."
    )


RetrievalOutcome = Literal["found", "nothing_found"]


class MemoryStructure(BaseModel):
    """Rows that a structural view hands to the **Graph renderer**.

    They are raw ``memory`` rows plus a ``doc_rank`` that is never stored. In
    ``rag`` mode the edges are not stored either.
    :mod:`tree.memory.rag.structure` builds them at read time.
    """

    nodes: list[dict[str, Any]] = Field(default_factory=list)
    edges: list[dict[str, Any]] = Field(default_factory=list)


class RetrievalResult(BaseModel):
    """Ranked parents, which are the answer of ``rag`` mode."""

    parents: list[RetrievedParent] = Field(
        default_factory=list, description="Best-scoring parent first."
    )
    outcome: RetrievalOutcome = Field(
        default="found",
        description=(
            "``nothing_found`` iff the seed search kept no hits (the vector leg "
            "gated on ``query.min_vector_score``, the text leg on "
            "``query.text_min_match_ratio`` (K of M query terms)); "
            "``found`` otherwise."
        ),
    )
    search_mode: SearchMode = Field(
        default="hybrid",
        description=(
            "The **Search mode** the seed search ran in, copied off "
            "``HybridSearchResult``: ``text_only`` / ``vector_only`` means one "
            "leg was unavailable, so these parents may miss matches."
        ),
    )
