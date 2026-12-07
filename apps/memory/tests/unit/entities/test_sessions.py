"""Unit tests for the current-user session pointer (``tree.entities.sessions``).

``resolve_user`` decides which tenant every operator entrypoint acts as, so
its precedence (explicit ``user_id`` > ``user_identifier`` > current session)
and its refusals run against the real test MongoDB, not a mock.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from beanie import PydanticObjectId

from tree.entities.sessions import (
    CURRENT_SESSION_ID,
    Session,
    resolve_user,
    resolve_user_id,
    set_current_user,
)
from tree.entities.users import User


async def _new_user() -> User:
    user = User(identifier=f"{uuid4().hex}@example.com")
    await user.insert()
    return user


@pytest.fixture(autouse=True)
async def _no_current_session(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """Start and end every test with no session pointer and no env fallback."""

    monkeypatch.delenv("USER_ID", raising=False)
    monkeypatch.delenv("USER_IDENTIFIER", raising=False)
    collection = Session.get_pymongo_collection()
    await collection.delete_one({"_id": CURRENT_SESSION_ID})
    yield
    await collection.delete_one({"_id": CURRENT_SESSION_ID})


class TestResolveUserPrecedence:
    async def test_explicit_user_id_wins_over_identifier_and_session(self) -> None:
        by_id, by_identifier, current = (
            await _new_user(),
            await _new_user(),
            await _new_user(),
        )
        await set_current_user(current.id)

        user = await resolve_user(
            user_id=str(by_id.id), user_identifier=by_identifier.identifier
        )

        assert user.id == by_id.id

    async def test_identifier_wins_over_session(self) -> None:
        by_identifier, current = await _new_user(), await _new_user()
        await set_current_user(current.id)

        user = await resolve_user(user_identifier=by_identifier.identifier)

        assert user.id == by_identifier.id

    async def test_no_override_falls_back_to_the_current_session_user(self) -> None:
        current = await _new_user()
        await set_current_user(current.id)

        user = await resolve_user()

        assert user.id == current.id


class TestResolveUserRefusals:
    async def test_malformed_user_id_is_refused(self) -> None:
        with pytest.raises(ValueError, match="not a valid Mongo ObjectId"):
            await resolve_user(user_id="not-an-oid")

    async def test_unknown_user_id_is_refused(self) -> None:
        with pytest.raises(ValueError, match="No user found for user_id="):
            await resolve_user(user_id=str(PydanticObjectId()))

    async def test_unknown_identifier_is_refused(self) -> None:
        with pytest.raises(ValueError, match="No user found for identifier="):
            await resolve_user(user_identifier=f"{uuid4().hex}@example.com")

    async def test_no_override_and_no_session_is_refused(self) -> None:
        with pytest.raises(ValueError, match="no current user is set"):
            await resolve_user()

    async def test_a_dangling_session_pointer_is_refused(self) -> None:
        await set_current_user(PydanticObjectId())

        with pytest.raises(ValueError, match="no current user is set"):
            await resolve_user()


class TestResolveUserIdEnvFallback:
    async def test_user_id_env_var_is_used_when_no_argument_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user = await _new_user()
        monkeypatch.setenv("USER_ID", str(user.id))

        assert await resolve_user_id() == user.id

    async def test_user_identifier_env_var_is_used_when_no_argument_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        user = await _new_user()
        monkeypatch.setenv("USER_IDENTIFIER", user.identifier)

        assert await resolve_user_id() == user.id

    async def test_an_explicit_argument_wins_over_the_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explicit, from_env = await _new_user(), await _new_user()
        monkeypatch.setenv("USER_ID", str(from_env.id))

        assert await resolve_user_id(user_id=str(explicit.id)) == explicit.id
