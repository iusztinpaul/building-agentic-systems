"""The ``User`` entity and the lookup of active users."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from beanie import Document as BeanieDocument
from beanie import Indexed, Insert, PydanticObjectId, after_event
from pydantic import Field

from tree.config.app_config import app_config
from tree.entities.memory import (
    ACTIVE_USER_FILTER,
    MEMORY_COLLECTION,
    MemoryEntry,
    NodeType,
    build_node_id,
)

if TYPE_CHECKING:
    from pymongo.asynchronous.database import AsyncDatabase

logger = logging.getLogger(__name__)


class User(BeanieDocument):
    """A tenant.

    There is no ``self_person_id`` field. In ``graphrag`` mode the
    ``person:self`` node with ``properties.is_active_user`` is the only record
    of who the user is, so two sources cannot drift. In ``rag`` mode that node
    does not exist.
    """

    identifier: Indexed(str, unique=True)

    attributes: dict[str, Any] = Field(default_factory=dict)

    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    class Settings:
        name = "users"

    @after_event(Insert)
    async def after_insert(self) -> None:
        await self.ensure_self_person()

    async def ensure_self_person(self) -> None:
        """Create the user's ``person:self`` node in ``graphrag`` mode.

        An existing user can lack the node, because the user was created in
        ``rag`` mode or the ``memory`` collection was dropped. The node has no
        ``embedding`` until the indexing backfill adds one.
        """

        mode = app_config.memory.mode
        if mode != "graphrag":
            logger.debug(
                "Self-person node skipped for user_id=%s: memory.mode=%s writes "
                "document + chunk rows only",
                self.id,
                mode,
            )
            return

        node_id = build_node_id(self.id, NodeType.PERSON, "self")
        now = datetime.now(UTC)

        properties: dict[str, Any] = {**(self.attributes or {}), "is_active_user": True}

        canonical_name = self.attributes.get("name") or self.identifier

        payload: dict[str, Any] = {
            "id": node_id,
            "user_id": self.id,
            "kind": "node",
            "type": NodeType.PERSON.value,
            "subtype": "individual",
            "name": "self",
            "canonical_name": canonical_name,
            "properties": properties,
            "aliases": [],
            "confidence": 1.0,
            "sources": [],
            "created_at": now,
            "updated_at": now,
        }

        collection = MemoryEntry.get_pymongo_collection()
        await collection.update_one(
            {"_id": node_id},
            {"$setOnInsert": payload},
            upsert=True,
        )

        logger.info(
            "Self-person node upserted for user_id=%s at _id=%s",
            self.id,
            node_id,
        )


def normalize_identifier(identifier: str) -> str:
    """Return the form in which a new identifier is stored.

    Horizon does not document the case of an account email.
    """

    return identifier.strip().lower()


async def find_user_by_identifier(identifier: str) -> User | None:
    """Look a user up by identifier and ignore the case.

    A stored identifier can hold upper case letters. The regex misses the
    unique index, but the collection holds only one row per person.
    """

    pattern = f"^{re.escape(normalize_identifier(identifier))}$"
    return await User.find_one({"identifier": {"$regex": pattern, "$options": "i"}})


async def select_active_user_ids(
    *,
    database: AsyncDatabase,
) -> list[PydanticObjectId]:
    """Return the ids of the active users.

    In ``graphrag`` mode a user without a ``person:self`` node is skipped. In
    ``rag`` mode every user is active. The ids are sorted so that the fan-out
    order is the same on every run.
    """

    if app_config.memory.mode == "rag":
        users = database[User.Settings.name].find({}, {"_id": 1})
        return sorted([doc["_id"] async for doc in users], key=str)

    collection = database[MEMORY_COLLECTION]
    cursor = collection.find(
        {
            "kind": "node",
            "type": NodeType.PERSON.value,
            "name": "self",
            **ACTIVE_USER_FILTER,
        },
        {"user_id": 1},
    )
    seen: set[PydanticObjectId] = set()
    out: list[PydanticObjectId] = []
    async for doc in cursor:
        uid = doc.get("user_id")
        if uid is None or uid in seen:
            continue
        seen.add(uid)
        out.append(uid)
    out.sort(key=str)
    return out
