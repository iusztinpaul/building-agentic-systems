"""Unit tests for the search indexes, the embedding backfill and the reset."""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure
from pytest_mock import MockerFixture

from tests.unit.conftest import TEST_DATABASE, patch_sleep
from tests.unit.memory.conftest import FakeCursor
from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.clusters import (
    MEMORY_CLUSTERS_COLLECTION,
    ClusterCentroid,
    MemoryCluster,
)
from tree.entities.memory import (
    MEMORY_COLLECTION,
    ChunkViz,
    MemoryEntry,
    NodeType,
    from_stored_vector,
    to_stored_vector,
)
from tree.memory.rag.indexing import (
    _SEARCH_INDEX_READY_TIMEOUT_S,
    TEXT_SEARCH_INDEX_NAME,
    VECTOR_INDEX_NAME,
    _wait_for_search_index_ready,
    embed_nodes,
    ensure_indexes,
    reset_embeddings,
)
from tree.models.base import BaseEmbeddingModel, EmbeddingRole
from tree.models.exceptions import ExtractionError
from tree.models.fake_model import FakeEmbeddingModel

_NOW = datetime(2026, 9, 19, 12, 0, tzinfo=UTC)
_VECTOR = [0.1, 0.2, 0.3, 0.4]


@pytest.fixture(autouse=True)
def poll_sleep(mocker: MockerFixture) -> AsyncMock:
    """The readiness poll's sleep, stubbed so no test waits for it."""

    return patch_sleep(mocker, "tree.memory.rag.indexing")


def _index_collection(
    live: list[dict[str, Any]] | None = None, classic: tuple[str, ...] = ()
) -> AsyncMock:
    """A collection double that records every index change in ``events``.

    An unnamed ``list_search_indexes`` answers ``live``; a named one is the
    readiness poll and answers an entry that is ready at once.
    """

    collection = AsyncMock()
    events: list[tuple[str, str]] = []

    async def list_search(name: str | None = None) -> FakeCursor:
        if name is None:
            return FakeCursor(live or [])
        events.append(("wait", name))
        return FakeCursor([{"name": name}])

    async def create(*, model: dict[str, Any]) -> None:
        events.append(("create", model["name"]))

    async def update(name: str, definition: dict[str, Any]) -> None:
        events.append(("update", name))

    async def drop_classic(name: str) -> None:
        events.append(("drop_classic", name))

    collection.list_search_indexes = list_search
    collection.create_search_index.side_effect = create
    collection.update_search_index.side_effect = update
    collection.index_information.return_value = {"_id_": {}} | dict.fromkeys(
        classic, {}
    )
    collection.drop_index.side_effect = drop_classic
    collection.events = events
    return collection


async def _ensure(collection: AsyncMock, dimensions: int = 8) -> None:
    await ensure_indexes(
        {"db": {MEMORY_COLLECTION: collection}},
        "db",
        embedding_model=FakeEmbeddingModel(dimensions=dimensions),
    )


async def _definitions(dimensions: int = 8) -> dict[str, dict[str, Any]]:
    """The definitions sent to a database that has no search index."""

    collection = _index_collection()
    await _ensure(collection, dimensions)
    models = [
        call.kwargs["model"] for call in collection.create_search_index.await_args_list
    ]
    return {model["name"]: model["definition"] for model in models}


async def _live_indexes(dimensions: int = 8) -> dict[str, dict[str, Any]]:
    return {
        name: {"name": name, "latestDefinition": definition}
        for name, definition in (await _definitions(dimensions)).items()
    }


class TestEnsureIndexes:
    async def test_creates_and_awaits_each_index_before_retiring_the_old_one(
        self,
    ) -> None:
        collection = _index_collection(classic=("text_index",))

        await _ensure(collection)

        assert collection.events == [
            ("create", VECTOR_INDEX_NAME),
            ("wait", VECTOR_INDEX_NAME),
            ("create", TEXT_SEARCH_INDEX_NAME),
            ("wait", TEXT_SEARCH_INDEX_NAME),
            ("drop_classic", "text_index"),
        ]

    async def test_vector_index_holds_the_models_vectors_and_filters_by_tenant(
        self,
    ) -> None:
        fields = (await _definitions(dimensions=42))[VECTOR_INDEX_NAME]["fields"]

        assert [f["numDimensions"] for f in fields if f["type"] == "vector"] == [42]
        assert {f["path"] for f in fields if f["type"] == "filter"} >= {
            "user_id",
            "kind",
            "type",
            "subtype",
            "merged_into",
        }

    async def test_text_index_nests_properties_and_filters_by_tenant(self) -> None:
        """A dotted key would index a field literally named ``properties.content``."""

        mappings = (await _definitions())[TEXT_SEARCH_INDEX_NAME]["mappings"]

        assert not [path for path in mappings["fields"] if "." in path]
        assert mappings["fields"]["properties"]["type"] == "document"
        assert "content" in mappings["fields"]["properties"]["fields"]
        assert mappings["fields"]["user_id"] == {"type": "objectId"}

    @pytest.mark.parametrize(
        "echo",
        ["as-sent", "definition-key", "server-defaults", "dynamic-omitted"],
    )
    async def test_up_to_date_indexes_are_left_alone(self, echo: str) -> None:
        """What a server adds to or omits from its echo is not drift."""

        live = copy.deepcopy(await _live_indexes())
        text = live[TEXT_SEARCH_INDEX_NAME]["latestDefinition"]["mappings"]
        if echo == "definition-key":
            for entry in live.values():
                entry["definition"] = entry.pop("latestDefinition")
        elif echo == "server-defaults":
            text["fields"]["name"] |= {"indexOptions": "offsets", "store": True}
            text["fields"]["kind"]["normalizer"] = "none"
            text["fields"]["properties"]["dynamic"] = False
            text["fields"]["created_at"] = {"type": "date"}
        elif echo == "dynamic-omitted":
            del text["dynamic"]
        collection = _index_collection(live=list(live.values()))

        await _ensure(collection)

        assert collection.events == []

    @pytest.mark.parametrize("missing_filter", [None, "subtype"])
    async def test_vector_index_drift_is_updated_in_place(
        self, missing_filter: str | None
    ) -> None:
        live = await _live_indexes(dimensions=8 if missing_filter else 1536)
        definition = live[VECTOR_INDEX_NAME]["latestDefinition"]
        definition["fields"] = [
            field for field in definition["fields"] if field["path"] != missing_filter
        ]
        collection = _index_collection(live=list(live.values()))

        await _ensure(collection)

        assert collection.events == [
            ("update", VECTOR_INDEX_NAME),
            ("wait", VECTOR_INDEX_NAME),
        ]
        collection.update_search_index.assert_awaited_once_with(
            VECTOR_INDEX_NAME, (await _definitions())[VECTOR_INDEX_NAME]
        )

    @pytest.mark.parametrize("drift", ["analyzer", "filter-type", "filter", "dynamic"])
    async def test_text_index_drift_is_updated_in_place(self, drift: str) -> None:
        live = copy.deepcopy(await _live_indexes())
        mappings = live[TEXT_SEARCH_INDEX_NAME]["latestDefinition"]["mappings"]
        if drift == "analyzer":
            content = mappings["fields"]["properties"]["fields"]["content"]
            content["analyzer"] = "lucene.standard"
        elif drift == "filter-type":
            mappings["fields"]["kind"] = {"type": "string"}
        elif drift == "filter":
            del mappings["fields"]["subtype"]
        else:
            mappings["dynamic"] = True
        collection = _index_collection(live=list(live.values()))

        await _ensure(collection)

        assert collection.events == [
            ("update", TEXT_SEARCH_INDEX_NAME),
            ("wait", TEXT_SEARCH_INDEX_NAME),
        ]
        collection.update_search_index.assert_awaited_once_with(
            TEXT_SEARCH_INDEX_NAME, (await _definitions())[TEXT_SEARCH_INDEX_NAME]
        )

    async def test_retiring_an_index_a_concurrent_run_dropped_is_fine(self) -> None:
        collection = _index_collection(classic=("text_index",))
        collection.drop_index.side_effect = OperationFailure("index not found", code=27)

        await _ensure(collection)

        collection.drop_index.assert_awaited_once()

    async def test_any_other_drop_failure_propagates(self) -> None:
        collection = _index_collection(classic=("text_index",))
        collection.drop_index.side_effect = OperationFailure("not allowed")

        with pytest.raises(OperationFailure, match="not allowed"):
            await _ensure(collection)

    async def test_the_free_tier_index_cap_is_explained(self) -> None:
        collection = _index_collection()
        collection.create_search_index.side_effect = OperationFailure(
            "The maximum number of FTS indexes has been reached for this instance size."
        )

        with pytest.raises(RuntimeError, match=f"'{VECTOR_INDEX_NAME}'.*stray index"):
            await _ensure(collection)

    async def test_other_create_failures_do_not_read_as_the_cap(self) -> None:
        collection = _index_collection()
        collection.create_search_index.side_effect = OperationFailure("mongot is down")

        with pytest.raises(OperationFailure, match="mongot is down"):
            await _ensure(collection)


class _ScriptedCatalogue:
    """Answers one scripted index entry per poll; the last one repeats."""

    def __init__(self, *entries: dict[str, Any] | None) -> None:
        self._entries = list(entries)
        self.polls = 0

    async def list_search_indexes(self, name: str) -> FakeCursor:
        self.polls += 1
        entry = self._entries[0] if len(self._entries) == 1 else self._entries.pop(0)
        return FakeCursor([] if entry is None else [{"name": name, **entry}])


def _versioned(status: str, *, latest: int, serving: list[int]) -> dict[str, Any]:
    """An entry whose hosts each answer queries with a ``serving`` version."""

    return {
        "status": status,
        "queryable": True,
        "latestDefinitionVersion": {"version": latest},
        "statusDetail": [
            {"mainIndex": {"definitionVersion": {"version": version}}}
            for version in serving
        ],
    }


class TestSearchIndexReadiness:
    @pytest.mark.parametrize(
        "entries",
        [
            [
                None,
                {"status": "PENDING"},
                {"status": "BUILDING", "queryable": False},
                {"status": "READY", "queryable": True},
            ],
            [{"status": "BUILDING"}, {"status": "READY"}],
            [
                _versioned("READY", latest=1, serving=[0, 0]),
                _versioned("BUILDING", latest=1, serving=[1, 0]),
                _versioned("READY", latest=1, serving=[1, 1]),
            ],
            [{"type": "search"}],
        ],
        ids=[
            "fresh-build",
            "status-only",
            "update-served-by-every-host",
            "deployment-without-readiness-fields",
        ],
    )
    async def test_waits_until_the_newest_definition_serves(
        self, poll_sleep: AsyncMock, entries: list[dict[str, Any] | None]
    ) -> None:
        catalogue = _ScriptedCatalogue(*entries, {"status": "FAILED"})

        await _wait_for_search_index_ready(catalogue, "an_index")

        assert catalogue.polls == len(entries)
        assert poll_sleep.await_count == len(entries) - 1

    @pytest.mark.parametrize("queryable", [True, False])
    async def test_a_failed_build_raises_even_while_the_old_one_serves(
        self, queryable: bool
    ) -> None:
        catalogue = _ScriptedCatalogue({"status": "FAILED", "queryable": queryable})

        with pytest.raises(RuntimeError, match="'an_index'.*FAILED"):
            await _wait_for_search_index_ready(catalogue, "an_index")

    async def test_a_slow_build_is_given_up_without_failing(
        self, poll_sleep: AsyncMock
    ) -> None:
        catalogue = _ScriptedCatalogue({"status": "BUILDING", "queryable": False})

        await _wait_for_search_index_ready(catalogue, "an_index")

        waited = sum(call.args[0] for call in poll_sleep.await_args_list)
        assert waited == _SEARCH_INDEX_READY_TIMEOUT_S


class _SpyEmbeddingModel(BaseEmbeddingModel):
    """Records texts and roles; rejects ``poison`` the way the provider does."""

    def __init__(self, poison: str | None = None) -> None:
        self._poison = poison
        self.texts: list[str] = []
        self.roles: set[EmbeddingRole | None] = set()

    @property
    def dimensions(self) -> int:
        return len(_VECTOR)

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        if any(self._poison and self._poison in text for text in texts):
            raise ExtractionError("invalid elements", status_code=400)
        self.texts.extend(texts)
        self.roles.add(input_type)
        return [_VECTOR for _ in texts]


@pytest.fixture
async def mongo() -> AsyncIterator[AsyncMongoClient]:
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(), TEST_DATABASE
    )
    yield client
    await client[TEST_DATABASE][MEMORY_COLLECTION].delete_many({})
    await client[TEST_DATABASE][MEMORY_CLUSTERS_COLLECTION].delete_many({})


async def _seed(
    user_id: PydanticObjectId,
    name: str,
    node_type: NodeType,
    *,
    subtype: str | None = None,
    embedded: bool = False,
    **properties: Any,
) -> str:
    """Insert one row the way production stores it; return its id."""

    row_id = f"{user_id}:{name}"
    clustered = embedded and subtype == "child"
    await MemoryEntry(
        id=row_id,
        user_id=user_id,
        kind="node",
        type=node_type,
        subtype=subtype,
        name=name,
        properties=properties,
        cluster_id=2 if clustered else None,
        viz=ChunkViz(x=1.0, y=2.0, run_id="run-1") if clustered else None,
        created_at=_NOW,
        updated_at=_NOW,
    ).insert()
    if embedded:
        await MemoryEntry.get_pymongo_collection().update_one(
            {"_id": row_id}, {"$set": {"embedding": to_stored_vector(_VECTOR)}}
        )
    return row_id


async def _seed_one_of_each(
    user_id: PydanticObjectId, *, embedded: bool
) -> dict[str, str]:
    """A child, a person and a preference, plus the rows that never carry a vector."""

    await _seed(user_id, "parent", NodeType.CHUNK, subtype="parent", content="long")
    await _seed(user_id, "doc", NodeType.DOCUMENT, title="Memory")
    return {
        "child": await _seed(
            user_id,
            "child",
            NodeType.CHUNK,
            subtype="child",
            embedded=embedded,
            title="Memory",
            heading_path=["Retrieval"],
            content="a passage",
        ),
        "person": await _seed(user_id, "alice", NodeType.PERSON, embedded=embedded),
        "preference": await _seed(
            user_id,
            "dark-mode",
            NodeType.PREFERENCE,
            embedded=embedded,
            statement="prefers dark mode",
        ),
    }


async def _rows(user_id: PydanticObjectId) -> dict[str, dict[str, Any]]:
    collection = MemoryEntry.get_pymongo_collection()
    return {
        row["_id"]: row async for row in collection.find({"user_id": user_id}, sort=[])
    }


_MODES = pytest.mark.parametrize(
    ("mode", "vector_rows"),
    [("rag", {"child"}), ("graphrag", {"child", "person", "preference"})],
)


class TestEmbedNodes:
    @_MODES
    async def test_fills_exactly_the_rows_that_should_carry_a_vector(
        self,
        mongo: AsyncMongoClient,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
        vector_rows: set[str],
    ) -> None:
        monkeypatch.setattr(app_config.memory, "mode", mode)
        user_id, other_user = PydanticObjectId(), PydanticObjectId()
        ids = await _seed_one_of_each(user_id, embedded=False)
        await _seed_one_of_each(other_user, embedded=False)
        await _seed(user_id, "done", NodeType.CHUNK, subtype="child", embedded=True)
        await MemoryEntry.get_pymongo_collection().update_one(
            {"_id": ids["child"]}, {"$unset": {"embedding": ""}}
        )
        model = _SpyEmbeddingModel()

        count = await embed_nodes(mongo, TEST_DATABASE, model, user_id)

        text_of = {
            "child": "Memory\nRetrieval\n\na passage",
            "person": "person: alice",
            "preference": "prefers dark mode",
        }
        assert count == len(vector_rows)
        assert sorted(model.texts) == sorted(text_of[row] for row in vector_rows)
        assert model.roles == {"document"}
        rows = await _rows(user_id)
        assert {row_id for row_id, row in rows.items() if row.get("embedding")} == {
            *(ids[row] for row in vector_rows),
            f"{user_id}:done",
        }
        stored = from_stored_vector(rows[ids["child"]]["embedding"])
        assert stored == pytest.approx(_VECTOR)
        assert not any(row["embedding"] for row in (await _rows(other_user)).values())
        assert await embed_nodes(mongo, TEST_DATABASE, model, user_id) == 0

    async def test_a_rejected_row_stays_pending_for_the_next_run(
        self, mongo: AsyncMongoClient
    ) -> None:
        user_id = PydanticObjectId()
        for name in ("good", "poison"):
            await _seed(user_id, name, NodeType.CHUNK, subtype="child", content=name)

        first = await embed_nodes(
            mongo, TEST_DATABASE, _SpyEmbeddingModel(poison="poison"), user_id
        )
        retry = _SpyEmbeddingModel()
        second = await embed_nodes(mongo, TEST_DATABASE, retry, user_id)

        assert (first, second) == (1, 1)
        assert retry.texts == ["poison"]

    async def test_fewer_vectors_than_rows_raises_and_writes_nothing(
        self, mongo: AsyncMongoClient, mocker: MockerFixture
    ) -> None:
        user_id = PydanticObjectId()
        for name in ("one", "two"):
            await _seed(user_id, name, NodeType.CHUNK, subtype="child", content=name)
        model = _SpyEmbeddingModel()
        mocker.patch.object(model, "embed", AsyncMock(return_value=[_VECTOR]))

        with pytest.raises(ValueError):
            await embed_nodes(mongo, TEST_DATABASE, model, user_id)

        assert not any(row["embedding"] for row in (await _rows(user_id)).values())


class TestResetEmbeddings:
    @_MODES
    async def test_empties_only_the_vectors_the_backfill_refills(
        self,
        mongo: AsyncMongoClient,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
        vector_rows: set[str],
    ) -> None:
        monkeypatch.setattr(app_config.memory, "mode", mode)
        user_id, other_user = PydanticObjectId(), PydanticObjectId()
        ids = await _seed_one_of_each(user_id, embedded=True)
        await _seed_one_of_each(other_user, embedded=True)
        before, other_before = await _rows(user_id), await _rows(other_user)

        count = await reset_embeddings(mongo, TEST_DATABASE, user_id)

        after = await _rows(user_id)
        reset_ids = {ids[row] for row in vector_rows}
        assert count == len(reset_ids)
        assert {i for i in after if after[i] != before[i]} == reset_ids
        assert not any("embedding" in after[row_id] for row_id in reset_ids)
        assert after[ids["child"]]["viz"] is None
        assert after[ids["child"]]["cluster_id"] is None
        assert await _rows(other_user) == other_before

        refilled = await embed_nodes(
            mongo, TEST_DATABASE, _SpyEmbeddingModel(), user_id
        )
        assert refilled == count

    async def test_a_second_reset_writes_nothing(self, mongo: AsyncMongoClient) -> None:
        user_id = PydanticObjectId()
        await _seed_one_of_each(user_id, embedded=True)
        await reset_embeddings(mongo, TEST_DATABASE, user_id)
        after_first = await _rows(user_id)

        assert await reset_embeddings(mongo, TEST_DATABASE, user_id) == 0
        assert await _rows(user_id) == after_first

    async def test_dry_run_counts_without_writing(
        self, mongo: AsyncMongoClient
    ) -> None:
        user_id = PydanticObjectId()
        await _seed_one_of_each(user_id, embedded=True)
        before = await _rows(user_id)

        count = await reset_embeddings(mongo, TEST_DATABASE, user_id, dry_run=True)

        assert count > 0
        assert await _rows(user_id) == before

    async def test_cluster_rows_are_left_for_the_next_clustering_run(
        self, mongo: AsyncMongoClient
    ) -> None:
        user_id = PydanticObjectId()
        await _seed_one_of_each(user_id, embedded=True)
        await MemoryCluster(
            id=f"{user_id}:cluster:2",
            user_id=user_id,
            run_id="run-1",
            cluster_id=2,
            label="Cluster 1",
            size=3,
            centroid=ClusterCentroid(x=0.0, y=0.0),
            created_at=_NOW,
        ).insert()

        await reset_embeddings(mongo, TEST_DATABASE, user_id)

        assert await MemoryCluster.find({"user_id": user_id}).count() == 1
