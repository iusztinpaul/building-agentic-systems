"""The current user of the command line and the harness."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

from beanie import Document as BeanieDocument
from beanie import PydanticObjectId
from pydantic import Field

from tree.entities.users import User

logger = logging.getLogger(__name__)

CURRENT_SESSION_ID = "current"


class Session(BeanieDocument):
    """Pointer to the current user.

    The fixed ``_id`` keeps the collection at one row.
    """

    id: str = Field(default=CURRENT_SESSION_ID)
    user_id: PydanticObjectId
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    class Settings:
        name = "sessions"


async def set_current_user(user_id: PydanticObjectId) -> Session:
    now = datetime.now(UTC)
    collection = Session.get_pymongo_collection()
    await collection.update_one(
        {"_id": CURRENT_SESSION_ID},
        {"$set": {"user_id": user_id, "updated_at": now}},
        upsert=True,
    )
    return Session(id=CURRENT_SESSION_ID, user_id=user_id, updated_at=now)


async def get_current_user_id() -> PydanticObjectId | None:
    session = await Session.get(CURRENT_SESSION_ID)
    return session.user_id if session is not None else None


async def get_current_user() -> User | None:
    """Return ``None`` when no user is set or the user no longer exists."""

    user_id = await get_current_user_id()
    if user_id is None:
        return None
    return await User.get(user_id)


async def get_user_by_identifier(identifier: str) -> User | None:
    return await User.find_one(User.identifier == identifier)


async def resolve_user(
    *, user_id: str | None = None, user_identifier: str | None = None
) -> User:
    """Return the user to act as.

    ``user_id`` wins over ``user_identifier``, which wins over the current
    user. A user that cannot be found raises ``ValueError``, so a caller never
    acts on the wrong tenant.
    """

    if user_id:
        try:
            oid = PydanticObjectId(user_id)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                f"user_id {user_id!r} is not a valid Mongo ObjectId"
            ) from exc
        user = await User.get(oid)
        if user is None:
            raise ValueError(f"No user found for user_id={user_id}")
        return user

    if user_identifier:
        user = await get_user_by_identifier(user_identifier)
        if user is None:
            raise ValueError(f"No user found for identifier={user_identifier!r}")
        return user

    user = await get_current_user()
    if user is None:
        raise ValueError(
            "No user_id/user_identifier given and no current user is set. "
            "Run `make memory-signup` or `make memory-set-current-user` first."
        )
    return user


async def resolve_user_id(
    user_id: str | None = None, user_identifier: str | None = None
) -> PydanticObjectId:
    """Resolve the target user of a command-line entry point.

    The ``USER_ID`` and ``USER_IDENTIFIER`` environment variables fill in a
    missing argument.
    """

    user = await resolve_user(
        user_id=user_id or os.environ.get("USER_ID"),
        user_identifier=user_identifier or os.environ.get("USER_IDENTIFIER"),
    )
    logger.info("Resolved target user: id=%s identifier=%s", user.id, user.identifier)
    return user.id
