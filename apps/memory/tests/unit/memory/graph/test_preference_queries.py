from __future__ import annotations

from datetime import UTC, datetime

import pytest
from beanie import PydanticObjectId

from tree.entities.memory import MemoryEntry, NodeType
from tree.entities.ontology import PreferenceCategory
from tree.memory.graph.kgquery import KGQuery

_JAN, _FEB, _MAR = (datetime(2026, month, 1, tzinfo=UTC) for month in (1, 2, 3))


async def _preference(
    user_id: PydanticObjectId,
    name: str,
    *,
    category: str = "ui",
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
) -> None:
    await MemoryEntry(
        id=f"{user_id}:preference:{name}",
        user_id=user_id,
        kind="node",
        type=NodeType.PREFERENCE,
        name=name,
        properties={"statement": name, "category": category},
        valid_from=valid_from,
        valid_until=valid_until,
        created_at=_JAN,
        updated_at=_JAN,
    ).insert()


@pytest.fixture
async def user_id() -> PydanticObjectId:
    """A user who switched from light to dark in February, plus another user."""

    user = PydanticObjectId()
    await _preference(user, "light", valid_from=_JAN, valid_until=_FEB)
    await _preference(user, "dark", valid_from=_FEB)
    await _preference(user, "undated", category="food")
    await _preference(PydanticObjectId(), "other-user")
    return user


async def test_current_preferences_exclude_superseded_ones(
    user_id: PydanticObjectId,
) -> None:
    query = KGQuery(user_id)

    everything = await query.find_current_preferences()
    ui_only = await query.find_current_preferences(category=PreferenceCategory.UI)

    assert {row.name for row in everything} == {"dark", "undated"}
    assert {row.name for row in ui_only} == {"dark"}


@pytest.mark.parametrize(
    ("ts", "category", "expected"),
    [
        (datetime(2025, 12, 1, tzinfo=UTC), None, {"undated"}),
        (_JAN, None, {"light", "undated"}),
        (_FEB, None, {"dark", "undated"}),
        (_MAR, PreferenceCategory.UI, {"dark"}),
    ],
    ids=["before-any", "valid-from-inclusive", "valid-until-exclusive", "category"],
)
async def test_preferences_at_a_point_in_time(
    user_id: PydanticObjectId,
    ts: datetime,
    category: PreferenceCategory | None,
    expected: set[str],
) -> None:
    rows = await KGQuery(user_id).find_preferences_at(ts, category=category)

    assert {row.name for row in rows} == expected
