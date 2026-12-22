"""``User``: the self-person node it seeds and who counts as an active user."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from beanie import PydanticObjectId

from tree.config.app_config import app_config
from tree.entities.memory import MemoryEntry, memory_indexes
from tree.entities.users import User, select_active_user_ids

SignUp = Callable[..., Awaitable[User]]


@pytest.fixture
def graphrag(monkeypatch) -> None:
    monkeypatch.setattr(app_config.memory, "mode", "graphrag")


@pytest.fixture
def rag(monkeypatch) -> None:
    monkeypatch.setattr(app_config.memory, "mode", "rag")


@pytest.fixture
async def sign_up() -> AsyncIterator[SignUp]:
    """Insert a user with a unique identifier; remove it and its rows afterwards."""

    ids: list[PydanticObjectId | None] = []

    async def _sign_up(**attributes: Any) -> User:
        user = User(identifier=f"{uuid4()}@example.com", attributes=attributes)
        await user.insert()
        ids.append(user.id)
        return user

    yield _sign_up
    await User.find({"_id": {"$in": ids}}).delete()
    await MemoryEntry.get_pymongo_collection().delete_many({"user_id": {"$in": ids}})


async def _memory_rows(user: User) -> list[dict[str, Any]]:
    collection = MemoryEntry.get_pymongo_collection()
    return await collection.find({"user_id": user.id}).to_list()


@pytest.mark.usefixtures("graphrag")
class TestSelfPersonNode:
    async def test_sign_up_seeds_one_pending_self_person(self, sign_up) -> None:
        user = await sign_up(name="Paul", locale="en-US")

        (row,) = await _memory_rows(user)
        assert row["_id"] == f"{user.id}:person:self"
        assert (row["kind"], row["type"], row["name"]) == ("node", "person", "self")
        assert row["canonical_name"] == "Paul"
        assert row["properties"] == {
            "name": "Paul",
            "locale": "en-US",
            "is_active_user": True,
        }
        assert "embedding" not in row

    async def test_a_user_without_a_name_is_called_by_the_identifier(
        self, sign_up
    ) -> None:
        user = await sign_up()

        (row,) = await _memory_rows(user)
        assert row["canonical_name"] == user.identifier

    async def test_attributes_cannot_switch_the_active_flag_off(self, sign_up) -> None:
        user = await sign_up(is_active_user=False)

        (row,) = await _memory_rows(user)
        assert row["properties"]["is_active_user"] is True

    async def test_ensuring_it_again_never_overwrites_the_node(self, sign_up) -> None:
        user = await sign_up(name="Paul")
        before = await _memory_rows(user)

        user.attributes["name"] = "Changed"
        await user.ensure_self_person()

        assert await _memory_rows(user) == before

    async def test_a_dropped_node_is_restored(self, sign_up) -> None:
        user = await sign_up()
        await MemoryEntry.get_pymongo_collection().delete_many({"user_id": user.id})

        await user.ensure_self_person()

        assert len(await _memory_rows(user)) == 1


@pytest.mark.usefixtures("rag")
async def test_rag_seeds_no_self_person(sign_up) -> None:
    assert await _memory_rows(await sign_up()) == []


class TestSelectActiveUserIds:
    async def test_graphrag_skips_a_user_without_a_self_person(
        self, sign_up, monkeypatch
    ) -> None:
        monkeypatch.setattr(app_config.memory, "mode", "rag")
        without_node = await sign_up()
        monkeypatch.setattr(app_config.memory, "mode", "graphrag")
        with_node = await sign_up()

        active = await select_active_user_ids(
            database=User.get_pymongo_collection().database
        )

        assert with_node.id in active
        assert without_node.id not in active
        assert active == sorted(set(active), key=str)

    @pytest.mark.usefixtures("rag")
    async def test_rag_returns_every_user(self, sign_up) -> None:
        users = [await sign_up() for _ in range(3)]

        active = await select_active_user_ids(
            database=User.get_pymongo_collection().database
        )

        assert {user.id for user in users} <= set(active)
        assert active == sorted(set(active), key=str)

    @pytest.mark.usefixtures("graphrag")
    async def test_the_graphrag_query_is_covered_by_the_partial_index(self) -> None:
        """MongoDB uses a partial index only when the query implies its filter."""

        database = MagicMock()
        find = database.__getitem__.return_value.find

        await select_active_user_ids(database=database)

        (partial_filter,) = [
            index.document["partialFilterExpression"]
            for index in memory_indexes("graphrag")
            if "partialFilterExpression" in index.document
        ]
        assert partial_filter.items() <= find.call_args.args[0].items()
