"""``KnowledgeGraphMetaState``: one timezone-aware watermark per user and job."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from beanie import PydanticObjectId
from pydantic import ValidationError

from tree.entities.meta_state import KnowledgeGraphMetaState, build_meta_state_id


def test_the_id_is_scoped_to_the_tenant_and_the_job() -> None:
    user_id = PydanticObjectId()

    assert build_meta_state_id(user_id, "dream") == f"{user_id}:dream"


@pytest.mark.parametrize("field", ["last_run_at", "updated_at"])
async def test_a_naive_datetime_is_rejected(field: str) -> None:
    user_id = PydanticObjectId()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    fields: dict[str, Any] = {
        "id": build_meta_state_id(user_id, "dream"),
        "user_id": user_id,
        "job": "dream",
        "last_run_at": now,
        "updated_at": now,
        field: now.replace(tzinfo=None),
    }

    with pytest.raises(ValidationError, match="timezone-aware"):
        KnowledgeGraphMetaState(**fields)
