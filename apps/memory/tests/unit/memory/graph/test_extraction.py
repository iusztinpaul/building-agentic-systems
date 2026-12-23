from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import pytest
from bson import BSON
from pytest_mock import MockerFixture

from tree.entities.memory import EdgeType, NodeType
from tree.entities.ontology import FactProperties
from tree.memory.graph import extraction
from tree.memory.graph.extraction import (
    _parse_extraction,
    build_structural_entries,
    extract_entities,
    extraction_prompt_identity,
)
from tree.memory.graph.types import ExtractedEdge, ExtractedNode, ExtractionResult
from tree.memory.rag.types import ChildChunk, ParentChunk
from tree.models.fake_model import FakeLLM

_URI = "https://example.com/article"


def _raw_edge(**overrides: Any) -> dict[str, Any]:
    """A valid ``alice -has_task-> write code`` emission; ``None`` removes a key."""

    edge = {
        "source_node_id": "alice",
        "source_type": "person",
        "target_node_id": "write code",
        "target_type": "object",
        "type": "related_to",
        "semantic_type": "has_task",
        **overrides,
    }
    return {key: value for key, value in edge.items() if value is not None}


def test_the_prompt_identity_follows_the_prompt_and_the_ontology(
    mocker: MockerFixture,
) -> None:
    original = extraction_prompt_identity()
    assert extraction_prompt_identity() == original

    mocker.patch.object(FactProperties, "__doc__", "A proposition.")
    new_ontology = extraction_prompt_identity()
    mocker.patch.object(extraction, "_SYSTEM_PROMPT", "Extract less. {ontology}")
    new_prompt = extraction_prompt_identity()

    assert len({original, new_ontology, new_prompt}) == 3


def test_the_prompt_identity_is_the_same_in_every_process() -> None:
    """A flow run is a new process, so an identity that followed the hash seed
    would never hit the cache.
    """

    probe = (
        "from tree.memory.graph.extraction import extraction_prompt_identity; "
        "print(extraction_prompt_identity())"
    )

    identities = {
        subprocess.run(
            [sys.executable, "-c", probe],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        for seed in ("1", "2")
    }

    assert len(identities) == 1
    assert len(identities.pop()) == 64


async def test_extraction_normalises_names_and_stamps_the_chunk() -> None:
    llm = FakeLLM(
        responses=[
            {
                "nodes": [
                    {"name": "  Alice Smith ", "type": "person"},
                    {"name": "Write code", "type": "object", "subtype": "task"},
                ],
                "edges": [_raw_edge(source_node_id=" Alice Smith")],
            }
        ]
    )

    result = await extract_entities(llm, "text", chunk_id="chunk-42")

    assert result.nodes == [
        ExtractedNode(name="alice smith", type=NodeType.PERSON, chunk_id="chunk-42"),
        ExtractedNode(
            name="write code",
            type=NodeType.OBJECT,
            subtype="task",
            chunk_id="chunk-42",
        ),
    ]
    assert result.edges == [
        ExtractedEdge(
            source_node_id="alice smith",
            source_type=NodeType.PERSON,
            target_node_id="write code",
            target_type=NodeType.OBJECT,
            type=EdgeType.RELATED_TO,
            semantic_type="has_task",
            chunk_id="chunk-42",
        )
    ]


def test_task_endpoint_type_is_normalised_to_object() -> None:
    """The LLM can mistake the ``task`` subtype of ``object`` for a node type."""

    result = _parse_extraction({"edges": [_raw_edge(target_type="task")]})

    assert [edge.target_type for edge in result.edges] == [NodeType.OBJECT]


@pytest.mark.parametrize(
    ("node", "reason"),
    [
        ({"name": "x", "type": "invalid_type"}, "unknown_type"),
        ({"name": "x", "type": "document"}, "non_extractable_type"),
        ({"name": "x"}, "missing_type"),
    ],
)
def test_invalid_node_is_dropped_with_its_reason(
    node: dict[str, Any], reason: str
) -> None:
    result = _parse_extraction({"nodes": [node]})

    assert result.nodes == []
    assert [(r.kind, r.reason, r.raw) for r in result.raw_rejections] == [
        ("node", reason, node)
    ]


@pytest.mark.parametrize(
    ("edge", "reason"),
    [
        (_raw_edge(type="todo"), "unknown_type"),
        (_raw_edge(type=None), "missing_type"),
        (_raw_edge(source_type=None), "missing_endpoint_type"),
        (_raw_edge(source_type="dragon"), "invalid_endpoint_type"),
        (_raw_edge(semantic_type=None), "missing_semantic_type"),
        (_raw_edge(semantic_type="dragon_breath"), "unknown_semantic"),
        (_raw_edge(source_type="object", target_type="person"), "disallowed_pair"),
        (
            _raw_edge(type="part_of", source_type="chunk", target_type="document"),
            "non_extractable_type",
        ),
    ],
)
def test_invalid_edge_is_dropped_with_its_reason(
    edge: dict[str, Any], reason: str
) -> None:
    result = _parse_extraction({"edges": [edge, _raw_edge()]})

    assert len(result.edges) == 1
    assert [(r.kind, r.reason, r.raw) for r in result.raw_rejections] == [
        ("edge", reason, edge)
    ]


def test_structural_edges_cover_the_hierarchy_without_crossing_parents() -> None:
    parents = [
        ParentChunk(
            index=index,
            content="parent",
            children=[ChildChunk(index=i, content="child") for i in range(n_children)],
        )
        for index, n_children in enumerate([2, 2])
    ]

    result = build_structural_entries(
        source_uri=_URI, parents=parents, reference_uris=["https://ref.com"]
    )

    p0, p1 = f"{_URI}#parent-0", f"{_URI}#parent-1"
    edges = [(e.type, e.source_node_id, e.target_node_id) for e in result.edges]
    assert result.nodes == []
    assert sorted(edges) == sorted(
        [
            (EdgeType.PART_OF, p0, _URI),
            (EdgeType.PART_OF, p1, _URI),
            (EdgeType.PART_OF, f"{p0}#child-0", p0),
            (EdgeType.PART_OF, f"{p0}#child-1", p0),
            (EdgeType.PART_OF, f"{p1}#child-0", p1),
            (EdgeType.PART_OF, f"{p1}#child-1", p1),
            (EdgeType.NEXT, p0, p1),
            (EdgeType.NEXT, f"{p0}#child-0", f"{p0}#child-1"),
            (EdgeType.NEXT, f"{p1}#child-0", f"{p1}#child-1"),
            (EdgeType.REFERENCED, _URI, "https://ref.com"),
        ]
    )


def test_an_empty_document_has_no_structural_edges() -> None:
    result = build_structural_entries(source_uri=_URI, parents=[])

    assert result.edges == []


def test_merge_keeps_the_output_of_both_chunks() -> None:
    first = _parse_extraction({"nodes": [{"name": "alice", "type": "person"}, {}]})
    second = _parse_extraction(
        {"nodes": [{"name": "bob", "type": "person"}], "edges": [_raw_edge(), {}]}
    )

    merged = first.merge(second)

    assert merged == ExtractionResult(
        nodes=[*first.nodes, *second.nodes],
        edges=second.edges,
        raw_rejections=[*first.raw_rejections, *second.raw_rejections],
    )
    assert len(merged.raw_rejections) == 2


async def test_characters_mongodb_cannot_store_are_removed_at_any_depth() -> None:
    llm = FakeLLM(
        responses=[
            {
                "nodes": [
                    {
                        "name": "ali\ud800ce",
                        "type": "person",
                        "properties": {"aliases": ["al\udfff", "b\x00ob"], "age": 3},
                    }
                ],
                "edges": [{"type": "nope\ud800"}],
            }
        ]
    )

    result = await extract_entities(llm, "text", chunk_id="chunk-42")

    (node,) = result.nodes
    assert (node.name, node.properties) == (
        "alice",
        {"aliases": ["al", "bob"], "age": 3},
    )
    BSON.encode(result.model_dump(mode="json"))
