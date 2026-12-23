"""LLM entity extraction and the deterministic structural edges.

Nothing here writes to MongoDB.
"""

import hashlib
import json
import logging
from typing import Any

from tree.entities.memory import (
    EdgeType,
    NodeType,
)
from tree.entities.ontology import (
    EDGE_CONSTRAINTS,
    LLM_EXTRACTABLE_EDGE_TYPES,
    LLM_EXTRACTABLE_NODE_TYPES,
    RELATION_SEMANTICS,
    get_ontology_schema,
)
from tree.memory.rag.cleaning import strip_invalid_chars
from tree.memory.rag.load import child_chunk_name, parent_chunk_name
from tree.memory.rag.types import ParentChunk
from tree.memory.graph.types import (
    ExtractedEdge,
    ExtractedNode,
    ExtractionResult,
    RawRejection,
)
from tree.models.base import BaseLLM

logger = logging.getLogger(__name__)


_SYSTEM_PROMPT = """\
You are a knowledge-graph extraction engine.

Given a chunk of text, extract entities (nodes) and relationships (edges)
according to the ontology below.  Return **only** valid JSON that matches
the output schema.

## Ontology
{ontology}

## Output schema
{{
  "nodes": [
    {{
      "name": "<canonical lowercase name>",
      "type": "<node type from ontology>",
      "subtype": "<subtype from the type's `subtypes` list, or null>",
      "properties": {{ ... }}
    }}
  ],
  "edges": [
    {{
      "source_node_id": "<name of source node>",
      "source_type": "<node type of source>",
      "target_node_id": "<name of target node>",
      "target_type": "<node type of target>",
      "type": "<edge type from ontology>",
      "semantic_type": "<one of the `semantic_types` keys when type=related_to, else null>",
      "properties": {{}}
    }}
  ]
}}

Rules:
- Node names MUST be lowercase.
- Only use node types and edge types listed in the ontology.
- When the ontology lists a `subtypes` array for a node type, pick the
  best matching subtype value from that array and put it on the node's
  `subtype` field. When the type has no `subtypes` array, omit `subtype`
  (or set it to null).
- Respect edge constraints (source_type → target_type).
- For `related_to` edges (the umbrella domain-relation edge), you MUST
  set `semantic_type` to one of the keys under `edge_types.related_to.semantic_types`
  in the ontology. The `(source_type, target_type)` pair MUST appear in
  that semantic's `allowed_pairs`. Use the semantic's `properties` schema
  to populate the edge's `properties`.
- For every other edge type, omit `semantic_type` (or set it to null).
- If no entities or relationships are found, return empty lists.

## Emitting facts vs. typed relations vs. preferences

Use this decision tree for any proposition of the form
"subject — predicate — object" (e.g. "Earth orbits the Sun",
"Paul works at Anthropic", "I prefer dark mode"):

1. **First-person preference** ("I prefer X over Y", "I like dark mode"):
   emit a `preference` node with the typed-slot properties shape:
     - `statement`: short canonical phrase, <=80 chars
       (e.g. "prefers dark mode")
     - `category`: one of the closed enum members surfaced under
       `node_types.preference.properties.category` (ui / language /
       food / communication / work_style / time / social / aesthetic /
       other). Use `other` only as a last resort.
     - `target` (optional): what is preferred (e.g. "dark mode")
     - `over` (optional): what is dis-preferred when comparative
     - `context` (optional): when / where the preference applies
     - `strength` (optional, defaults "moderate"): weak / moderate /
       strong
   Don't emit a fact or a typed edge for first-person preferences.
   Example: "I really love dark mode in editors" -> a `preference`
   node with `name="prefers-dark-mode"`, properties
   `{{"statement": "prefers dark mode", "category": "ui",
   "target": "dark mode", "context": "in editors",
   "strength": "strong"}}`.

   STRICT-MODE POLICY:
     * Preferences are first-person only. If the speaker attributes
       a preference to a third party ("Alice prefers vegetarian
       food"), DO NOT emit a `preference` node - emit a `fact`
       instead (see branch 3).
     * Do NOT emit any `has` edge. The pipeline writes the
       deterministic `has: person:self -> preference` edge itself
       post-extraction.
     * If you notice that the new preference CONTRADICTS an earlier
       preference the user expressed, just emit the new one; a
       resolver downstream handles bi-temporal supersession
       automatically.

2. **Both subject and object resolve to POLE+O entities AND the relation
   matches one of the registered `related_to` semantics**: emit a
   `related_to` edge with the matching `semantic_type`. Don't emit a fact.
   Example: "Anthropic is headquartered in San Francisco" → a
   `related_to + semantic_type=headquarters_at` edge from
   `organization:anthropic` to `location:san francisco`.

3. **Otherwise** — free-text subject or object, relation doesn't match
   any registered semantic, or the proposition is a third-party claim
   (e.g. "Alice prefers dark mode") — emit a `fact` node with
   `subject` / `predicate` / `object` properties. Facts are **island
   nodes**: do NOT emit any edge (`mentions`, `same_as`, `related_to`,
   `has`, ...) whose source or target is a `fact`. Such edges are
   rejected at the validator and add no value.
   Example: "Earth orbits the Sun" → a `fact` node with
   `name="earth-orbits-sun"` and properties `subject="earth"`,
   `predicate="orbits"`, `object="sun"` — and NO edges.

   Like preferences, contradictory facts (e.g. two statements on the
   same `(subject, predicate)`) are bi-temporally superseded by the
   resolver - just emit the new fact, don't try to retract the old.
"""


def extraction_system_prompt() -> str:
    ontology = json.dumps(get_ontology_schema(), indent=2)
    return _SYSTEM_PROMPT.format(ontology=ontology)


def extraction_prompt_identity() -> str:
    """Identify the system prompt as its SHA-256 hex digest.

    The cached extraction task takes this string as an input, so a change to the
    prompt or to the ontology misses the Prefect cache. Otherwise the cache would
    return the output of the old prompt.
    """

    return hashlib.sha256(extraction_system_prompt().encode()).hexdigest()


async def extract_entities(
    llm: BaseLLM, chunk: str, *, chunk_id: str = ""
) -> ExtractionResult:
    raw = await llm.generate_json(chunk, system=extraction_system_prompt())
    result = _parse_extraction(raw)

    for node in result.nodes:
        node.chunk_id = chunk_id
    for edge in result.edges:
        edge.chunk_id = chunk_id
    for rejection in result.raw_rejections:
        rejection.chunk_id = chunk_id

    return result


_LEGACY_NODE_TYPE_REWRITES: dict[str, tuple[NodeType, str]] = {
    "task": (NodeType.OBJECT, "task"),
}


def _strip_invalid(value: Any) -> Any:
    """Remove control characters and lone surrogates at any depth.

    An LLM can emit either as a JSON escape, and MongoDB refuses to store a lone
    surrogate.
    """

    if isinstance(value, str):
        return strip_invalid_chars(value)
    if isinstance(value, dict):
        return {
            _strip_invalid(key): _strip_invalid(item) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_strip_invalid(item) for item in value]
    return value


def _parse_extraction(raw: dict[str, Any]) -> ExtractionResult:
    """Validate the raw LLM output against the ontology.

    Dropped rows are returned in ``raw_rejections`` so that the pipeline can
    store them for audit. The LLM sometimes emits the ``task`` subtype as a
    type. That is rewritten to ``object`` instead of rejected.
    """

    raw = _strip_invalid(raw)
    nodes: list[ExtractedNode] = []
    raw_rejections: list[RawRejection] = []
    for n in raw.get("nodes", []):
        try:
            type_value = n["type"]
        except KeyError:
            logger.warning("Skipping node with missing type: %s", n)
            raw_rejections.append(
                RawRejection(kind="node", reason="missing_type", raw=dict(n))
            )
            continue

        legacy_rewrite = _LEGACY_NODE_TYPE_REWRITES.get(type_value)
        emitted_subtype = n.get("subtype")
        if legacy_rewrite is not None:
            node_type, derived_subtype = legacy_rewrite
            subtype: str | None = (
                emitted_subtype if emitted_subtype is not None else derived_subtype
            )
        else:
            try:
                node_type = NodeType(type_value)
            except ValueError:
                logger.warning("Skipping node with invalid type: %s", n)
                raw_rejections.append(
                    RawRejection(kind="node", reason="unknown_type", raw=dict(n))
                )
                continue
            subtype = emitted_subtype if emitted_subtype is not None else None

        if node_type not in LLM_EXTRACTABLE_NODE_TYPES:
            logger.warning("Skipping non-extractable node type: %s", node_type)
            raw_rejections.append(
                RawRejection(kind="node", reason="non_extractable_type", raw=dict(n))
            )
            continue
        nodes.append(
            ExtractedNode(
                name=str(n.get("name", "")).lower().strip(),
                type=node_type,
                subtype=subtype,
                properties=n.get("properties", {}),
            )
        )

    edges: list[ExtractedEdge] = []
    for e in raw.get("edges", []):
        raw_type = e.get("type")
        if raw_type is None:
            logger.warning("Skipping edge with missing type: %s", e)
            raw_rejections.append(
                RawRejection(kind="edge", reason="missing_type", raw=dict(e))
            )
            continue

        try:
            edge_type = EdgeType(raw_type)
        except ValueError:
            logger.warning("Skipping edge with invalid type: %s", e)
            raw_rejections.append(
                RawRejection(kind="edge", reason="unknown_type", raw=dict(e))
            )
            continue
        if edge_type not in LLM_EXTRACTABLE_EDGE_TYPES:
            logger.warning("Skipping non-extractable edge type: %s", edge_type)
            raw_rejections.append(
                RawRejection(kind="edge", reason="non_extractable_type", raw=dict(e))
            )
            continue

        try:
            src_type_value = e["source_type"]
            tgt_type_value = e["target_type"]
        except KeyError:
            logger.warning("Skipping edge with missing endpoint types: %s", e)
            raw_rejections.append(
                RawRejection(kind="edge", reason="missing_endpoint_type", raw=dict(e))
            )
            continue

        if src_type_value == "task":
            src_type_value = "object"
        if tgt_type_value == "task":
            tgt_type_value = "object"

        try:
            src_type = NodeType(src_type_value)
            tgt_type = NodeType(tgt_type_value)
        except ValueError:
            logger.warning("Skipping edge with invalid node types: %s", e)
            raw_rejections.append(
                RawRejection(kind="edge", reason="invalid_endpoint_type", raw=dict(e))
            )
            continue

        semantic_type = e.get("semantic_type")

        if edge_type == EdgeType.RELATED_TO:
            if not isinstance(semantic_type, str) or not semantic_type:
                logger.warning(
                    "Skipping related_to edge with missing semantic_type: %s", e
                )
                raw_rejections.append(
                    RawRejection(
                        kind="edge",
                        reason="missing_semantic_type",
                        raw=dict(e),
                    )
                )
                continue
            spec = RELATION_SEMANTICS.get(semantic_type)
            if spec is None:
                logger.warning(
                    "Skipping related_to edge with unknown semantic_type=%r: %s",
                    semantic_type,
                    e,
                )
                raw_rejections.append(
                    RawRejection(kind="edge", reason="unknown_semantic", raw=dict(e))
                )
                continue
            if (src_type.value, tgt_type.value) not in spec.allowed_pairs:
                logger.warning(
                    "related_to[%s] disallows pair (%s, %s); allowed=%s",
                    semantic_type,
                    src_type.value,
                    tgt_type.value,
                    spec.allowed_pairs,
                )
                raw_rejections.append(
                    RawRejection(kind="edge", reason="disallowed_pair", raw=dict(e))
                )
                continue
        else:
            constraints = EDGE_CONSTRAINTS.get(edge_type, [])
            if not any(
                src_type == c.source_type and tgt_type == c.target_type
                for c in constraints
            ):
                logger.warning(
                    "Edge %s violates constraint (expected one of %s, got %s→%s)",
                    edge_type,
                    [(c.source_type, c.target_type) for c in constraints],
                    src_type,
                    tgt_type,
                )
                raw_rejections.append(
                    RawRejection(kind="edge", reason="disallowed_pair", raw=dict(e))
                )
                continue
            semantic_type = None

        edges.append(
            ExtractedEdge(
                source_node_id=str(e.get("source_node_id", "")).lower().strip(),
                source_type=src_type,
                target_node_id=str(e.get("target_node_id", "")).lower().strip(),
                target_type=tgt_type,
                type=edge_type,
                semantic_type=semantic_type,
                properties=e.get("properties", {}),
            )
        )

    return ExtractionResult(nodes=nodes, edges=edges, raw_rejections=raw_rejections)


def build_structural_entries(
    *,
    source_uri: str,
    parents: list[ParentChunk],
    reference_uris: list[str] | None = None,
) -> ExtractionResult:
    """Build the edges between a document, its chunks, and its references.

    The endpoints are row names, which the pipeline maps to ids before it
    writes them. The pipeline also builds the ``mentions`` edges, because they
    need the resolved person ids. :mod:`tree.memory.rag.load` writes the
    ``document`` and ``chunk`` nodes.
    """

    doc_name = source_uri
    part_of_edges: list[ExtractedEdge] = []
    next_edges: list[ExtractedEdge] = []

    for parent in parents:
        parent_name = parent_chunk_name(source_uri, parent.index)
        part_of_edges.append(
            ExtractedEdge(
                source_node_id=parent_name,
                source_type=NodeType.CHUNK,
                target_node_id=doc_name,
                target_type=NodeType.DOCUMENT,
                type=EdgeType.PART_OF,
            )
        )
        if parent.index > 0:
            next_edges.append(
                ExtractedEdge(
                    source_node_id=parent_chunk_name(source_uri, parent.index - 1),
                    source_type=NodeType.CHUNK,
                    target_node_id=parent_name,
                    target_type=NodeType.CHUNK,
                    type=EdgeType.NEXT,
                )
            )

        for child in parent.children:
            child_name = child_chunk_name(source_uri, parent.index, child.index)
            part_of_edges.append(
                ExtractedEdge(
                    source_node_id=child_name,
                    source_type=NodeType.CHUNK,
                    target_node_id=parent_name,
                    target_type=NodeType.CHUNK,
                    type=EdgeType.PART_OF,
                )
            )
            if child.index > 0:
                next_edges.append(
                    ExtractedEdge(
                        source_node_id=child_chunk_name(
                            source_uri, parent.index, child.index - 1
                        ),
                        source_type=NodeType.CHUNK,
                        target_node_id=child_name,
                        target_type=NodeType.CHUNK,
                        type=EdgeType.NEXT,
                    )
                )

    referenced_edges = [
        ExtractedEdge(
            source_node_id=doc_name,
            source_type=NodeType.DOCUMENT,
            target_node_id=ref_uri,
            target_type=NodeType.DOCUMENT,
            type=EdgeType.REFERENCED,
        )
        for ref_uri in reference_uris or []
    ]

    return ExtractionResult(
        nodes=[],
        edges=[*part_of_edges, *next_edges, *referenced_edges],
    )
