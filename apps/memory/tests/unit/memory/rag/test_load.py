"""Unit tests for the RAG load stage (``tree.memory.rag.load``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pymongo.errors import AutoReconnect
from pytest_mock import MockerFixture

from tests.unit.conftest import TEST_DATABASE, patch_sleep
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.memory import MEMORY_COLLECTION, from_stored_vector
from tree.memory.rag.embedding import child_embedding_text
from tree.memory.rag.load import (
    LOAD_RETRIES,
    RagRowOp,
    batch_document_ops,
    build_rag_row_ops,
    child_row_id,
    document_row_id,
    load_rag_rows,
    parent_row_id,
)
from tree.memory.rag.types import ChildChunk, ParentChunk

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_DOCUMENT_ID = "507f1f77bcf86cd799439012"
_URI = "https://example.com/article"
_HEADING_PATH = ["Memory", "Retrieval"]
_METADATA = {
    "source_type": "web",
    "source_uri": _URI,
    "title": "Memory for AI Agents",
    "date": "2026-01-01",
}


def _ops(
    *children_per_parent: int,
    child_vectors: dict[str, list[float]] | None = None,
    source_uri: str = _URI,
    user_id: PydanticObjectId = _USER_ID,
) -> list[RagRowOp]:
    return build_rag_row_ops(
        user_id=user_id,
        document_id=_DOCUMENT_ID,
        parents=[
            ParentChunk(
                index=i,
                content=f"parent {i}",
                heading_path=_HEADING_PATH,
                children=[
                    ChildChunk(index=j, content=f"child {i}.{j}") for j in range(count)
                ],
            )
            for i, count in enumerate(children_per_parent)
        ],
        child_vectors=child_vectors or {},
        **{**_METADATA, "source_uri": source_uri},
    )


def _embedded_text(content: str) -> str:
    return child_embedding_text(
        title=_METADATA["title"], heading_path=_HEADING_PATH, content=content
    )


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(), TEST_DATABASE
    )
    yield client[TEST_DATABASE]
    await client[TEST_DATABASE][MEMORY_COLLECTION].delete_many({})


async def _rows(database: Any) -> dict[str, dict[str, Any]]:
    return {row["_id"]: row async for row in database[MEMORY_COLLECTION].find({})}


class TestStoredRows:
    async def test_a_document_is_stored_as_a_tree_of_node_rows(
        self, database: Any
    ) -> None:
        vector = [0.125, -0.25, 0.5]

        written = await load_rag_rows(
            database=database,
            documents_ops=[
                _ops(1, 2, child_vectors={_embedded_text("child 1.0"): vector})
            ],
        )

        rows = await _rows(database)
        document_id = document_row_id(_USER_ID, _URI)
        parents = [parent_row_id(_USER_ID, _URI, i) for i in range(2)]
        embedded_id = child_row_id(_USER_ID, _URI, 1, 0)
        assert written == len(rows) == 6
        assert {
            row_id: (row["type"], row["subtype"], row["parent_id"], row["chunk_index"])
            for row_id, row in rows.items()
        } == {
            document_id: ("document", None, None, None),
            parents[0]: ("chunk", "parent", document_id, 0),
            parents[1]: ("chunk", "parent", document_id, 1),
            child_row_id(_USER_ID, _URI, 0, 0): ("chunk", "child", parents[0], 0),
            embedded_id: ("chunk", "child", parents[1], 0),
            child_row_id(_USER_ID, _URI, 1, 1): ("chunk", "child", parents[1], 1),
        }
        assert all(
            (row["user_id"], row["kind"], row["sources"])
            == (_USER_ID, "node", [PydanticObjectId(_DOCUMENT_ID)])
            for row in rows.values()
        )
        assert rows[document_id]["properties"] == _METADATA
        chunk_metadata = {**_METADATA, "heading_path": _HEADING_PATH}
        assert rows[parents[1]]["properties"] == {
            **chunk_metadata,
            "content": "parent 1",
        }
        assert rows[embedded_id]["properties"] == {
            **chunk_metadata,
            "content": "child 1.0",
        }
        assert [row_id for row_id, row in rows.items() if "embedding" in row] == [
            embedded_id
        ]
        assert from_stored_vector(rows[embedded_id]["embedding"]) == vector

    async def test_a_document_without_chunks_still_gets_its_row(
        self, database: Any
    ) -> None:
        """Without it the document would stay pending forever."""

        await load_rag_rows(database=database, documents_ops=[_ops()])

        assert list(await _rows(database)) == [document_row_id(_USER_ID, _URI)]

    async def test_reloading_replaces_content_and_keeps_provenance(
        self, database: Any
    ) -> None:
        """No key of an older chunking survives; ``created_at`` and sources do."""

        child_id = child_row_id(_USER_ID, _URI, 0, 0)
        created_at = datetime(2020, 1, 1, tzinfo=UTC)
        earlier_source = PydanticObjectId()
        await load_rag_rows(
            database=database,
            documents_ops=[_ops(1, child_vectors={_embedded_text("child 0.0"): [0.5]})],
        )
        await database[MEMORY_COLLECTION].update_one(
            {"_id": child_id},
            {
                "$set": {
                    "properties.stale_key": "poison",
                    "properties.content": "old text",
                    "sources": [earlier_source],
                    "created_at": created_at,
                }
            },
        )

        await load_rag_rows(database=database, documents_ops=[_ops(1)])

        rows = await _rows(database)
        assert len(rows) == 3
        row = rows[child_id]
        assert row["properties"] == {
            **_METADATA,
            "heading_path": _HEADING_PATH,
            "content": "child 0.0",
        }
        assert "embedding" not in row
        assert row["created_at"] == created_at
        assert row["updated_at"] > created_at
        assert set(row["sources"]) == {earlier_source, PydanticObjectId(_DOCUMENT_ID)}


class TestReloadingAShorterDocument:
    async def test_only_the_chunks_it_no_longer_has_are_removed(
        self, database: Any
    ) -> None:
        """A longer URI that starts like this one belongs to another document."""

        neighbours = [f"{_URI}:p1", f"{_URI}/2"]
        others = [
            _ops(2, 2, source_uri=uri, user_id=user_id)
            for uri, user_id in [
                *((uri, _USER_ID) for uri in neighbours),
                (_URI, PydanticObjectId()),
            ]
        ]
        await load_rag_rows(database=database, documents_ops=others)
        kept = set(await _rows(database))
        await load_rag_rows(database=database, documents_ops=[_ops(3, 2)])

        written = await load_rag_rows(database=database, documents_ops=[_ops(1)])

        assert written == 3
        assert set(await _rows(database)) - kept == {
            document_row_id(_USER_ID, _URI),
            parent_row_id(_USER_ID, _URI, 0),
            child_row_id(_USER_ID, _URI, 0, 0),
        }
        assert kept < set(await _rows(database))

    async def test_the_edges_of_a_removed_chunk_go_with_it(self, database: Any) -> None:
        await load_rag_rows(database=database, documents_ops=[_ops(1, 1)])
        document = document_row_id(_USER_ID, _URI)
        first, second = (parent_row_id(_USER_ID, _URI, i) for i in range(2))
        edges = [(first, document), (second, document), (first, second)]
        await database[MEMORY_COLLECTION].insert_many(
            {
                "_id": f"{source}|part_of|{target}",
                "user_id": _USER_ID,
                "kind": "edge",
                "source_node_id": source,
                "target_node_id": target,
            }
            for source, target in edges
        )

        await load_rag_rows(database=database, documents_ops=[_ops(1)])

        rows = await _rows(database)
        assert [i for i, row in rows.items() if row["kind"] == "edge"] == [
            f"{first}|part_of|{document}"
        ]


@given(
    sizes=st.lists(st.integers(1, 12), max_size=12),
    batch_ops=st.integers(1, 15),
)
def test_batches_keep_documents_whole_and_lose_none(
    sizes: list[int], batch_ops: int
) -> None:
    """A split document would count as ingested with rows missing."""

    documents: list[Any] = [[(i, j) for j in range(n)] for i, n in enumerate(sizes)]

    batches = batch_document_ops(documents, batch_ops)

    assert [op for batch in batches for op in batch] == [
        op for ops in documents for op in ops
    ]
    owners = [{document for document, _ in batch} for batch in batches]
    assert sum(len(owner) for owner in owners) == len(documents)
    assert all(
        len(batch) <= batch_ops or len(owner) == 1
        for batch, owner in zip(batches, owners, strict=True)
    )
    assert all(
        len(batch) + sizes[min(following)] > batch_ops
        for batch, following in zip(batches, owners[1:], strict=False)
    )


class TestDroppedConnections:
    @pytest.fixture(autouse=True)
    def _no_backoff(self, mocker: MockerFixture) -> None:
        patch_sleep(mocker, "tree.memory.rag.load")

    async def test_a_dropped_batch_is_retried(self) -> None:
        collection = AsyncMock()
        collection.bulk_write.side_effect = [AutoReconnect("closed"), None]

        written = await load_rag_rows(
            database={MEMORY_COLLECTION: collection}, documents_ops=[_ops(1)]
        )

        assert written == 3
        assert collection.bulk_write.await_count == 2

    async def test_a_batch_that_keeps_dropping_raises_after_the_earlier_ones(
        self,
    ) -> None:
        collection = AsyncMock()
        collection.bulk_write.side_effect = [
            None,
            *[AutoReconnect("closed")] * LOAD_RETRIES,
        ]

        with pytest.raises(AutoReconnect):
            await load_rag_rows(
                database={MEMORY_COLLECTION: collection},
                documents_ops=[_ops(1), _ops(1)],
                batch_ops=3,
            )

        assert collection.bulk_write.await_count == 1 + LOAD_RETRIES

    async def test_nothing_to_write_skips_the_round_trip(self) -> None:
        collection = AsyncMock()

        written = await load_rag_rows(
            database={MEMORY_COLLECTION: collection}, documents_ops=[]
        )

        assert written == 0
        collection.bulk_write.assert_not_awaited()
