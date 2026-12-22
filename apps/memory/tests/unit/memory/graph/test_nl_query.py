from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pymongo.errors import OperationFailure

from tree.entities.memory import MEMORY_COLLECTION
from tree.memory.graph.nl_query import (
    _replace_embedding_placeholder,
    execute_nl_query,
    nl_to_pipeline,
    validate_pipeline,
)
from tree.models.exceptions import PipelineValidationError

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_VICTIM_ID = PydanticObjectId("507f1f77bcf86cd799439022")
_MATCH = {"$match": {"kind": "node"}}

_PREDICATES = st.sampled_from(
    [{}, {"kind": "node"}, {"user_id": _VICTIM_ID}, {"user_id": {"$ne": _USER_ID}}]
)
_VECTOR_SEARCH = st.builds(
    lambda predicate: {"$vectorSearch": {"queryVector": [0.1], "filter": predicate}},
    _PREDICATES,
)
_OTHER_STAGES = st.one_of(
    st.builds(lambda predicate: {"$match": predicate}, _PREDICATES),
    st.builds(
        lambda predicate: {
            "$graphLookup": {
                "from": MEMORY_COLLECTION,
                "restrictSearchWithMatch": predicate,
            }
        },
        _PREDICATES,
    ),
    st.builds(lambda size: {"$limit": size}, st.integers(1, 100)),
    st.sampled_from(
        [
            {"$group": {"_id": "$type", "items": {"$push": "$$ROOT"}}},
            {"$sample": {"size": 10}},
            {"$sort": {"name": 1}},
            {"$project": {"name": 1, "user_id": 1}},
            {"$unwind": "$tags"},
            {"$count": "total"},
            {"$sortByCount": "$user_id"},
            {"$addFields": {"x": 1}},
        ]
    ),
)
_PIPELINES = st.builds(
    lambda head, tail: [*head, *tail],
    st.lists(_VECTOR_SEARCH, max_size=1),
    st.lists(_OTHER_STAGES, min_size=1, max_size=4),
)


def _tenant_predicate(stage: dict[str, Any]) -> dict[str, Any] | None:
    """The predicate that scopes ``stage`` to a tenant, if the stage takes one."""

    if "$match" in stage:
        return stage["$match"]
    if "$vectorSearch" in stage:
        return stage["$vectorSearch"]["filter"]
    if "$graphLookup" in stage:
        return stage["$graphLookup"]["restrictSearchWithMatch"]
    return None


@given(pipeline=_PIPELINES)
def test_every_accepted_pipeline_reads_only_the_bound_tenant(
    pipeline: list[dict[str, Any]],
) -> None:
    result = validate_pipeline(pipeline, _USER_ID)

    first = _tenant_predicate(result[0])
    assert first is not None and "$graphLookup" not in result[0]
    predicates = [p for stage in result if (p := _tenant_predicate(stage)) is not None]
    assert all(predicate["user_id"] == _USER_ID for predicate in predicates)
    if "$vectorSearch" in pipeline[0]:
        assert "$vectorSearch" in result[0]


@given(pipeline=_PIPELINES, max_results=st.integers(1, 50))
def test_every_accepted_pipeline_is_capped_and_hides_the_vector(
    pipeline: list[dict[str, Any]], max_results: int
) -> None:
    requested = [stage["$limit"] for stage in pipeline if "$limit" in stage]

    result = validate_pipeline(pipeline, _USER_ID, max_results=max_results)

    limits = [stage["$limit"] for stage in result if "$limit" in stage]
    assert limits == [min(n, max_results) for n in requested] or limits == [max_results]
    assert result[-1] == {"$project": {"embedding": 0}}


def test_caller_predicates_survive_the_tenant_injection() -> None:
    result = validate_pipeline([_MATCH, {"$limit": 5}], _USER_ID, max_results=10)

    assert result == [
        {"$match": {"kind": "node", "user_id": _USER_ID}},
        {"$limit": 5},
        {"$project": {"embedding": 0}},
    ]


@pytest.mark.parametrize(
    "stage",
    [
        {"$out": "evil_collection"},
        {"$merge": "other"},
        {"$where": "this.kind == 'node'"},
        {"$lookup": {"from": MEMORY_COLLECTION, "pipeline": [_MATCH], "as": "x"}},
        {"$facet": {"leaked": [_MATCH]}},
        {"$unionWith": {"coll": MEMORY_COLLECTION, "pipeline": [_MATCH]}},
    ],
    ids=lambda stage: next(iter(stage)),
)
def test_writes_and_sub_pipelines_are_rejected(stage: dict[str, Any]) -> None:
    """Sub-pipelines never receive the tenant filter, so they would leak."""

    with pytest.raises(PipelineValidationError, match="not allowed"):
        validate_pipeline([_MATCH, stage], _USER_ID)


@pytest.mark.parametrize(
    "stage",
    [
        {"$match": {"$where": "sleep(1000)"}},
        {"$match": {"$or": [{"kind": "node"}, {"$where": "true"}]}},
        {"$match": {"$expr": {"$function": {"body": "f", "args": [], "lang": "js"}}}},
        {"$project": {"x": {"$function": {"body": "f", "args": [], "lang": "js"}}}},
        {"$group": {"_id": None, "x": {"$accumulator": {"lang": "js"}}}},
        {
            "$graphLookup": {
                "from": MEMORY_COLLECTION,
                "restrictSearchWithMatch": {"$where": "true"},
            }
        },
    ],
)
def test_server_side_javascript_is_rejected_at_any_depth(stage: dict[str, Any]) -> None:
    with pytest.raises(PipelineValidationError, match="not allowed"):
        validate_pipeline([_MATCH, stage], _USER_ID)


@pytest.mark.parametrize(
    "pipeline",
    [
        [],
        [{}],
        [_MATCH, {"$vectorSearch": {"queryVector": [0.1]}}],
        [_MATCH, {"$graphLookup": {"from": "other_collection"}}],
        [_MATCH, {"$graphLookup": {}}],
    ],
    ids=["empty", "empty-stage", "late-vector-search", "foreign-lookup", "no-from"],
)
def test_malformed_pipeline_is_rejected(pipeline: list[dict[str, Any]]) -> None:
    with pytest.raises(PipelineValidationError):
        validate_pipeline(pipeline, _USER_ID)


async def test_placeholder_is_replaced_by_the_embedded_question() -> None:
    model = AsyncMock()
    model.embed.return_value = [[0.1, 0.2]]
    search = {"queryVector": "__EMBED__", "queryText": "who wrote it?", "limit": 10}

    result = await _replace_embedding_placeholder([{"$vectorSearch": search}], model)

    assert result == [{"$vectorSearch": {"queryVector": [0.1, 0.2], "limit": 10}}]
    model.embed.assert_awaited_once_with(["who wrote it?"], input_type="query")


async def test_pipeline_without_placeholder_costs_no_embedding() -> None:
    model = AsyncMock()

    assert await _replace_embedding_placeholder([_MATCH], model) == [_MATCH]
    model.embed.assert_not_called()


async def test_placeholder_without_query_text_is_rejected() -> None:
    with pytest.raises(PipelineValidationError):
        await _replace_embedding_placeholder(
            [{"$vectorSearch": {"queryVector": "__EMBED__"}}], AsyncMock()
        )


@pytest.mark.parametrize("reply", [{"wrong_key": []}, {"pipeline": "not a list"}])
async def test_llm_reply_without_a_pipeline_is_rejected(reply: dict[str, Any]) -> None:
    llm = AsyncMock()
    llm.generate_json.return_value = reply

    with pytest.raises(PipelineValidationError):
        await nl_to_pipeline(llm, "find all nodes")


async def _rows() -> AsyncIterator[dict[str, Any]]:
    yield {"_id": "person:alice"}


async def _execute(
    llm_pipelines: list[list[dict[str, Any]]], aggregate: AsyncMock, **options: int
) -> tuple[list[dict[str, Any]], AsyncMock]:
    llm = AsyncMock()
    llm.generate_json.side_effect = [{"pipeline": p} for p in llm_pipelines]
    rows = await execute_nl_query(
        client={"db": {MEMORY_COLLECTION: MagicMock(aggregate=aggregate)}},
        database="db",
        query="find all people",
        llm=llm,
        embedding_model=AsyncMock(),
        user_id=_USER_ID,
        **options,
    )
    return rows, llm


async def test_the_guarded_pipeline_is_the_one_executed() -> None:
    aggregate = AsyncMock(return_value=_rows())

    rows, _ = await _execute([[_MATCH]], aggregate, max_results=7)

    assert rows == [{"_id": "person:alice"}]
    assert aggregate.await_args.args[0] == [
        {"$match": {"kind": "node", "user_id": _USER_ID}},
        {"$limit": 7},
        {"$project": {"embedding": 0}},
    ]


async def test_rejected_pipeline_is_retried_with_the_error() -> None:
    aggregate = AsyncMock(return_value=_rows())

    rows, llm = await _execute([[{"$out": "evil"}], [_MATCH]], aggregate, max_retries=1)

    assert rows == [{"_id": "person:alice"}]
    retry_prompt = llm.generate_json.await_args_list[1].args[0]
    assert "find all people" in retry_prompt
    assert "$out" in retry_prompt


async def test_mongo_failure_is_retried() -> None:
    aggregate = AsyncMock(side_effect=[OperationFailure("bad query"), _rows()])

    rows, _ = await _execute([[_MATCH], [_MATCH]], aggregate, max_retries=1)

    assert rows == [{"_id": "person:alice"}]


@pytest.mark.parametrize("max_retries", [0, 2])
async def test_last_error_is_raised_once_retries_run_out(max_retries: int) -> None:
    aggregate = AsyncMock(side_effect=OperationFailure("bad query"))

    with pytest.raises(OperationFailure):
        await _execute([[_MATCH]] * 5, aggregate, max_retries=max_retries)

    assert aggregate.await_count == 1 + max_retries
