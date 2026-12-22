"""``GraphFile``: one row per name and user, stamped with an aware datetime."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from beanie import PydanticObjectId
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from tree.entities.graph_files import GraphFile


async def test_a_naive_created_at_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        GraphFile(
            user_id=PydanticObjectId(),
            name="graph.html.gz",
            html_gz=b"gz",
            created_at=datetime(2026, 1, 1),
        )


async def test_an_aware_created_at_is_kept_for_the_ttl_to_count_from() -> None:
    written = datetime(2026, 1, 1, tzinfo=UTC)

    row = GraphFile(
        user_id=PydanticObjectId(),
        name="graph.html.gz",
        html_gz=b"gz",
        created_at=written,
    )

    assert row.created_at == written


async def test_a_name_is_unique_per_user() -> None:
    name = f"{uuid4()}.html.gz"
    owner, other = PydanticObjectId(), PydanticObjectId()

    try:
        await GraphFile(user_id=owner, name=name, html_gz=b"1").insert()
        await GraphFile(user_id=other, name=name, html_gz=b"2").insert()

        with pytest.raises(DuplicateKeyError):
            await GraphFile(user_id=owner, name=name, html_gz=b"3").insert()
    finally:
        await GraphFile.find({"name": name}).delete()
