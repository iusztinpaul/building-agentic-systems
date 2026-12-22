"""Unit tests for ``assert_settings_match_live_vector_index``."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from pytest_mock import MockerFixture

from tests.unit.memory.conftest import FakeCursor
from tree.memory.rag.indexing import (
    VECTOR_INDEX_NAME,
    assert_settings_match_live_vector_index,
)


def _client_with_indexes(*indexes: dict[str, Any]) -> dict[str, dict[str, AsyncMock]]:
    collection = AsyncMock()
    collection.list_search_indexes.return_value = FakeCursor(list(indexes))
    return {"db": {"memory": collection}}


def _vector_index(**vector_field: Any) -> dict[str, Any]:
    return {
        "name": VECTOR_INDEX_NAME,
        "latestDefinition": {
            "fields": [{"type": "vector", "path": "embedding", **vector_field}]
        },
    }


@pytest.fixture(autouse=True)
def _configured_for_1024_dimensions(mocker: MockerFixture) -> None:
    mocker.patch(
        "tree.memory.rag.indexing.app_config.models.search_embedding.dimensions",
        new=1024,
    )


async def test_matching_dimensions_pass() -> None:
    client = _client_with_indexes(_vector_index(numDimensions=1024))

    await assert_settings_match_live_vector_index(client, "db")


@pytest.mark.parametrize(
    ("index", "message"),
    [
        (_vector_index(numDimensions=384), "mismatch.*1024.*384"),
        (_vector_index(), "no parseable numDimensions"),
        ({"name": "another_index"}, "vector_index not found"),
    ],
    ids=["mismatch", "no-dimensions", "no-vector-index"],
)
async def test_an_index_that_cannot_hold_the_vectors_is_refused(
    index: dict[str, Any], message: str
) -> None:
    with pytest.raises(RuntimeError, match=message):
        await assert_settings_match_live_vector_index(_client_with_indexes(index), "db")
