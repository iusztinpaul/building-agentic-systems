"""Unit tests for the **Contextual header** (``tree.memory.rag.embedding``)."""

from __future__ import annotations

import pytest

from tree.memory.rag.embedding import child_embedding_text


@pytest.mark.parametrize(
    ("title", "heading_path", "expected"),
    [
        (
            "Memory for Agents",
            ["Retrieval", "  ", "Parents"],
            "Memory for Agents\nRetrieval > Parents\n\nbody  text\nline two",
        ),
        ("Memory for Agents", [], "Memory for Agents\n\nbody  text\nline two"),
        (None, ["Retrieval"], "Retrieval\n\nbody  text\nline two"),
        (None, [], "body  text\nline two"),
        ("   ", ["  "], "body  text\nline two"),
    ],
    ids=["title-and-headings", "title-only", "headings-only", "neither", "blank"],
)
def test_header_carries_only_the_parts_that_exist(
    title: str | None, heading_path: list[str], expected: str
) -> None:
    text = child_embedding_text(
        title=title, heading_path=heading_path, content="body  text\nline two"
    )

    assert text == expected


def test_control_characters_are_stripped_from_every_part() -> None:
    """The embeddings endpoint rejects them with HTTP 400."""

    text = child_embedding_text(
        title="Memory\x00 for Agents",
        heading_path=["Retr\ud800ieval"],
        content="bo\x07dy",
    )

    assert text == "Memory for Agents\nRetrieval\n\nbody"
