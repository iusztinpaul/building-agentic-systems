"""Unit tests for the rag layer's transit shapes (``tree.memory.rag.types``).

The splitter's output (``ChildChunk`` / ``ParentChunk``) plus the retrieval
contract's **Search mode** field, which an MCP client reads off the serialized
answer — so it has to be in the schema, not only on the instance.
"""

from __future__ import annotations

from tree.memory.rag.types import (
    ChildChunk,
    HybridSearchResult,
    MemoryStructure,
    ParentChunk,
    RetrievalResult,
)
from tree.memory.graph.types import QueryResult


class TestChildChunk:
    def test_requires_index_and_content(self) -> None:
        child = ChildChunk(index=2, content="body")

        assert (child.index, child.content) == (2, "body")

    def test_carries_no_heading_path_of_its_own(self) -> None:
        """A child inherits its parent's heading path (ADR-006 §6) — storing a
        second copy per child would be denormalisation nobody reads."""

        assert "heading_path" not in ChildChunk.model_fields


class TestParentChunk:
    def test_heading_path_and_children_default_to_empty(self) -> None:
        parent = ParentChunk(index=0, content="body")

        assert parent.heading_path == []
        assert parent.children == []

    def test_round_trips_through_model_dump(self) -> None:
        parent = ParentChunk(
            index=0,
            content="body",
            heading_path=["Memory", "Retrieval"],
            children=[ChildChunk(index=0, content="body")],
        )

        assert ParentChunk.model_validate(parent.model_dump()) == parent

    def test_defaults_are_not_shared_between_instances(self) -> None:
        first = ParentChunk(index=0, content="a")
        second = ParentChunk(index=1, content="b")

        first.heading_path.append("Memory")

        assert second.heading_path == []


def test_retrieval_result_has_search_mode() -> None:
    schema = RetrievalResult.model_json_schema()

    assert "search_mode" in schema["properties"]
    assert RetrievalResult().search_mode == "hybrid"


def test_hybrid_search_result_defaults_to_no_hits_in_hybrid_mode() -> None:
    result = HybridSearchResult()

    assert result.hits == []
    assert result.search_mode == "hybrid"


class TestMemoryStructure:
    def test_nodes_and_edges_default_to_empty(self) -> None:
        structure = MemoryStructure()

        assert (structure.nodes, structure.edges) == ([], [])

    def test_defaults_are_not_shared_between_instances(self) -> None:
        first, second = MemoryStructure(), MemoryStructure()
        first.nodes.append({"_id": "doc1"})

        assert second.nodes == []

    def test_the_graphrag_query_result_is_a_memory_structure(self) -> None:
        # Every renderer entry point takes a MemoryStructure; the graphrag
        # QueryResult must keep passing without a conversion.
        assert isinstance(QueryResult(), MemoryStructure)
