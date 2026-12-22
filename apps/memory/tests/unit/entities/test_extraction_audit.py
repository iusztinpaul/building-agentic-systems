"""The size cap on what one malformed LLM emission may write to the audit."""

from __future__ import annotations

from typing import Any

import pytest

from tree.entities.extraction_audit import truncate_raw_row, truncate_raw_value


@pytest.mark.parametrize("value", ["alice", 42, None, ["bad"], {"role": "cto"}])
def test_a_small_value_is_kept_as_is(value: Any) -> None:
    assert truncate_raw_value(value) == value


@pytest.mark.parametrize("character", ["x", "é", "🙂"], ids=["ascii", "2B", "4B"])
def test_a_huge_value_becomes_a_short_marked_string(character: str) -> None:
    truncated = truncate_raw_value([character * 100_000])

    assert isinstance(truncated, str)
    assert "truncated" in truncated
    assert character in truncated
    assert len(truncated.encode()) < 2_000


def test_a_row_keeps_every_key_and_its_small_values() -> None:
    truncated = truncate_raw_row({"huge": "x" * 100_000, "name": "alice"})

    assert set(truncated) == {"huge", "name"}
    assert truncated["name"] == "alice"
    assert "truncated" in truncated["huge"]
    assert len(truncated["huge"]) < 10_000
