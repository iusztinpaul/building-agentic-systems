"""Answer natural-language questions with LLM-written MongoDB pipelines."""

import json
import logging
from typing import Any

from beanie import PydanticObjectId
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure

from tree.config.app_config import app_config
from tree.entities.memory import EdgeType, MEMORY_COLLECTION, NodeType
from tree.entities.ontology import EDGE_CONSTRAINTS, NODE_PROPERTIES
from tree.models.base import BaseEmbeddingModel, BaseLLM
from tree.models.exceptions import PipelineValidationError
from tree.observability import span, track

logger = logging.getLogger(__name__)

_EMBED_PLACEHOLDER = "__EMBED__"

_ALLOWED_STAGES = frozenset(
    {
        "$vectorSearch",
        "$match",
        "$project",
        "$sort",
        "$limit",
        "$skip",
        "$count",
        "$group",
        "$unwind",
        "$graphLookup",
        "$addFields",
        "$sample",
        "$sortByCount",
        "$bucket",
        "$bucketAuto",
        "$redact",
    }
)

_JAVASCRIPT_OPERATORS = frozenset({"$where", "$function", "$accumulator"})


def build_nl_query_system_prompt() -> str:
    """Build the system prompt from every ontology registry.

    ``get_ontology_schema`` covers only the types that the LLM may extract. A
    query can target all of them.
    """

    node_sections: list[str] = []
    for nt in NodeType:
        props_cls = NODE_PROPERTIES.get(nt)
        if props_cls:
            schema = props_cls.model_json_schema()
            props_json = json.dumps(schema.get("properties", {}), indent=2)
        else:
            props_json = "{}"
        node_sections.append(f"  - {nt.value}: properties schema = {props_json}")
    node_types_block = "\n".join(node_sections)

    edge_sections: list[str] = []
    for et in EdgeType:
        constraints = EDGE_CONSTRAINTS.get(et)
        if constraints:
            for constraint in constraints:
                edge_sections.append(
                    f"  - {et.value}: {constraint.source_type.value} -> "
                    f"{constraint.target_type.value} ({constraint.description})"
                )
        else:
            edge_sections.append(f"  - {et.value}")
    edge_types_block = "\n".join(edge_sections)

    return f"""\
You are a MongoDB aggregation pipeline generator for a knowledge graph.

## Collection: `{MEMORY_COLLECTION}`

All nodes and edges live in a single collection.

### Node document shape
- `_id`: string, format `"type:name"` (e.g. `"person:alice"`)
- `kind`: `"node"`
- `type`: one of the node types below
- `name`: string. Absent on `document` and `chunk` rows — match those on \
`properties.title` / `properties.source_uri` instead.
- `properties`: dict (schema varies by node type)
- `embedding`: vector (BSON float32 binData, NOT an array — never filter on it with \
`$size` or `embedding.0`; absent on rows without a vector) — do NOT return this field
- `subtype`: string, present on some rows. On a `chunk` row it is exactly \
`"parent"` (large, ~4096 tokens, what a reader wants to read, never embedded) \
or `"child"` (small, ~256 tokens, the embedded search unit). ALWAYS filter on \
it when counting or listing chunks — `{{"$match": {{"type": "chunk", \
"subtype": "parent"}}}}` — otherwise parents and children are counted together.
- `parent_id`: string, the `_id` of the row that CONTAINS this one — a child \
chunk's parent chunk, and a parent chunk's `document` row. Present on every \
`chunk` row in both memory modes.
- `chunk_index`: integer, the 0-based position of this row among its siblings \
(children within their parent, parents within their document). Sort on it to \
read a document in order.

Walk the hierarchy with `parent_id` alone, in EITHER direction and WITHOUT \
`$graphLookup`: down = `{{"$match": {{"parent_id": "<row _id>"}}}}` (the \
children of a parent, or the parents of a document); up = read the row's own \
`parent_id` and `$match` that `_id`. The levels are always \
`document` -> `chunk`/`parent` -> `chunk`/`child`, so two hops reach any level.

### Edge document shape
- `_id`: string, format `"source_node_id|edge_type|target_node_id"` \
(e.g. `"person:alice|todo|task:write report"`)
- `kind`: `"edge"`
- `type`: one of the edge types below
- `source_node_id`: string (node `_id`)
- `target_node_id`: string (node `_id`)
- `source_type`: node type of source
- `target_type`: node type of target

## Node types and property schemas
{node_types_block}

## Edge types and constraints (source_type -> target_type)
{edge_types_block}

## Available indexes
- **Text index** on fields: `name`, `properties.content`, `properties.aliases`
- **Vector search index** named `"vector_index"` on field `embedding` (cosine similarity)

## Vector search
To perform vector (semantic) search, use a `$vectorSearch` stage as the **first** \
stage of the pipeline with this exact placeholder:
```json
{{
  "$vectorSearch": {{
    "index": "vector_index",
    "path": "embedding",
    "queryVector": "{_EMBED_PLACEHOLDER}",
    "queryText": "<your search text here>",
    "numCandidates": 100,
    "limit": 10,
    "filter": {{"kind": "node"}}
  }}
}}
```
The system will replace `"{_EMBED_PLACEHOLDER}"` with the actual embedding vector \
computed from `queryText`, then remove the `queryText` field before execution.

## Output format
Return a JSON object with a single key `"pipeline"` containing the aggregation \
pipeline as an array of stage objects:
```json
{{"pipeline": [<stage1>, <stage2>, ...]}}
```

## Safety rules
- ONLY use read operations. NEVER use `$out`, `$merge`, `$delete`, `$drop`, \
`$where`, `$function`, `$accumulator`, or any write operation.
- DO NOT use any sub-pipeline-bearing stage — they are all rejected by the \
validator because their nested pipelines bypass the tenant filter. The \
specific forbidden stages are:
  - `$lookup` — both the sub-pipeline form and the \
`localField`/`foreignField` form are rejected. Use `$graphLookup` for \
joins; it is properly tenant-scoped via `restrictSearchWithMatch`.
  - `$facet` — its per-field sub-pipelines are not tenant-scoped. Run \
separate flat queries instead of faceting, or use `$group` for \
single-pipeline aggregations.
  - `$unionWith` — its sub-pipeline is not tenant-scoped. Run separate \
queries and combine client-side instead.
- Keep pipelines flat: no nested `pipeline` arrays anywhere.
- For `$graphLookup`, the `from` field MUST be `"{MEMORY_COLLECTION}"`.
- Always include a `$limit` stage to cap results.
- Do NOT include `embedding` in returned fields.
- Tenant scoping is enforced by the server: a leading `{{"$match": \
{{"user_id": <bound>}}}}` is prepended automatically when your pipeline \
doesn't begin with `$match` or `$vectorSearch`, and the bound `user_id` \
overwrites any value you supply in `$match`, `$vectorSearch.filter`, or \
`$graphLookup.restrictSearchWithMatch`. You may still emit your own \
leading `$match` for clarity; just don't try to set `user_id` yourself.
"""


def validate_pipeline(
    pipeline: list[dict[str, Any]],
    user_id: PydanticObjectId,
    *,
    max_results: int | None = None,
) -> list[dict[str, Any]]:
    """Check that ``pipeline`` is read-only and return it with safety guards.

    The guards scope it to ``user_id``, cap it at ``max_results`` rows, and
    remove ``embedding`` from the output.
    """

    max_results = max_results if max_results is not None else app_config.mcp.max_results

    if not pipeline:
        raise PipelineValidationError("Pipeline is empty")

    _reject_javascript(pipeline)

    has_limit = False
    for idx, stage in enumerate(pipeline):
        stage_keys = list(stage.keys())
        if not stage_keys:
            raise PipelineValidationError(f"Stage {idx} is empty")

        stage_name = stage_keys[0]

        if stage_name not in _ALLOWED_STAGES:
            raise PipelineValidationError(
                f"Stage '{stage_name}' is not allowed. "
                f"Allowed stages: {sorted(_ALLOWED_STAGES)}"
            )

        if stage_name == "$vectorSearch" and idx != 0:
            raise PipelineValidationError(
                "$vectorSearch must be the first stage of the pipeline"
            )

        if stage_name == "$graphLookup":
            from_col = stage[stage_name].get("from", "")
            if from_col != MEMORY_COLLECTION:
                raise PipelineValidationError(
                    f"{stage_name} 'from' must be '{MEMORY_COLLECTION}', got '{from_col}'"
                )

        if stage_name == "$limit":
            has_limit = True

    safe_pipeline = _inject_user_id(list(pipeline), user_id)
    if not has_limit:
        safe_pipeline.append({"$limit": max_results})
    else:
        for stage in safe_pipeline:
            if "$limit" in stage and stage["$limit"] > max_results:
                stage["$limit"] = max_results
    safe_pipeline.append({"$project": {"embedding": 0}})

    return safe_pipeline


def _reject_javascript(value: Any) -> None:
    """Refuse operators that run JavaScript on the server, at any depth.

    They nest inside allowed stages, where the stage allow-list cannot see them.
    """

    if isinstance(value, dict):
        for key, nested in value.items():
            if key in _JAVASCRIPT_OPERATORS:
                raise PipelineValidationError(f"Operator '{key}' is not allowed.")
            _reject_javascript(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_javascript(nested)


def _inject_user_id(
    pipeline: list[dict[str, Any]],
    user_id: PydanticObjectId,
) -> list[dict[str, Any]]:
    """Scope ``pipeline`` to ``user_id``.

    The LLM is never trusted to pick the tenant, so any ``user_id`` it supplies
    is overwritten. A first stage such as ``$group`` would read every tenant's
    rows, so a ``$match`` on ``user_id`` is put in front of it.
    ``$vectorSearch`` must be the first stage, so its ``filter`` is scoped
    instead.

    Only top-level stages are scoped. A stage in ``_ALLOWED_STAGES`` must
    therefore hold no sub-pipeline and must not read the collection on its own.
    ``$lookup``, ``$facet``, and ``$unionWith`` break that rule and would leak
    rows from other tenants. ``$graphLookup`` is allowed because its
    ``restrictSearchWithMatch`` can be scoped.
    """

    needs_prepend = True
    if pipeline:
        first_stage_keys = list(pipeline[0].keys())
        if first_stage_keys and first_stage_keys[0] in ("$match", "$vectorSearch"):
            needs_prepend = False

    working = (
        [{"$match": {"user_id": user_id}}, *pipeline] if needs_prepend else pipeline
    )

    out: list[dict[str, Any]] = []
    for stage in working:
        if "$vectorSearch" in stage:
            vs = dict(stage["$vectorSearch"])
            existing_filter = vs.get("filter") or {}
            if not isinstance(existing_filter, dict):
                existing_filter = {}
            vs["filter"] = {**existing_filter, "user_id": user_id}
            out.append({"$vectorSearch": vs})
            continue
        if "$match" in stage:
            match = stage["$match"]
            if isinstance(match, dict):
                out.append({"$match": {**match, "user_id": user_id}})
            else:
                out.append(stage)
            continue
        if "$graphLookup" in stage:
            gl = dict(stage["$graphLookup"])
            restrict = gl.get("restrictSearchWithMatch") or {}
            if isinstance(restrict, dict):
                gl["restrictSearchWithMatch"] = {**restrict, "user_id": user_id}
            out.append({"$graphLookup": gl})
            continue
        out.append(stage)
    return out


async def _replace_embedding_placeholder(
    pipeline: list[dict[str, Any]],
    embedding_model: BaseEmbeddingModel,
) -> list[dict[str, Any]]:
    """Replace the ``__EMBED__`` placeholder with the vector of ``queryText``."""

    needs_embedding = any(
        "$vectorSearch" in stage
        and stage["$vectorSearch"].get("queryVector") == _EMBED_PLACEHOLDER
        for stage in pipeline
    )
    if not needs_embedding:
        return pipeline

    with span("embed_query_vector"):
        for stage in pipeline:
            if "$vectorSearch" not in stage:
                continue

            vs = stage["$vectorSearch"]
            if vs.get("queryVector") != _EMBED_PLACEHOLDER:
                continue

            query_text = vs.pop("queryText", None)
            if not query_text:
                raise PipelineValidationError(
                    "$vectorSearch has __EMBED__ placeholder but no queryText field"
                )

            vectors = await embedding_model.embed([query_text], input_type="query")
            vs["queryVector"] = vectors[0]

    return pipeline


@track(name="nl_to_pipeline")
async def nl_to_pipeline(
    llm: BaseLLM,
    query: str,
) -> list[dict[str, Any]]:
    with span("build_system_prompt"):
        system_prompt = build_nl_query_system_prompt()
    result = await llm.generate_json(query, system=system_prompt)

    pipeline = result.get("pipeline")
    if not isinstance(pipeline, list):
        raise PipelineValidationError(
            f"LLM response missing 'pipeline' key or not a list: {result}"
        )

    return pipeline


@track(name="execute_nl_query")
async def execute_nl_query(
    client: AsyncMongoClient,
    database: str,
    query: str,
    llm: BaseLLM,
    embedding_model: BaseEmbeddingModel,
    user_id: PydanticObjectId,
    *,
    max_retries: int | None = None,
    max_results: int | None = None,
) -> list[dict[str, Any]]:
    """Answer ``query`` from the user's graph.

    A failed pipeline goes back to the LLM with its error, up to
    ``max_retries`` times.
    """

    max_retries = max_retries if max_retries is not None else app_config.mcp.max_retries
    collection = client[database][MEMORY_COLLECTION]

    current_prompt = query
    last_error: Exception | None = None

    for attempt in range(1 + max_retries):
        try:
            pipeline = await nl_to_pipeline(llm, current_prompt)
            pipeline = validate_pipeline(pipeline, user_id, max_results=max_results)
            pipeline = await _replace_embedding_placeholder(pipeline, embedding_model)

            logger.info(
                "Executing NL query (attempt %d/%d): %s",
                attempt + 1,
                1 + max_retries,
                json.dumps(pipeline, default=str),
            )

            with span("execute_aggregation"):
                cursor = await collection.aggregate(pipeline, maxTimeMS=10_000)
                results: list[dict[str, Any]] = []
                async for doc in cursor:
                    results.append(doc)

            logger.info("NL query returned %d documents", len(results))
            return results

        except (PipelineValidationError, OperationFailure) as exc:
            last_error = exc
            logger.warning("NL query attempt %d failed: %s", attempt + 1, exc)
            current_prompt = (
                f"Original query: {query}\n\n"
                f"The pipeline failed with this error: {exc}\n\n"
                f"Fix the pipeline to avoid this error."
            )

    raise last_error  # type: ignore[misc]
