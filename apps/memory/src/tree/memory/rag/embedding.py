"""The **Contextual header** and the embedding text of a **Child chunk**."""

from __future__ import annotations

from tree.memory.rag.cleaning import strip_invalid_chars

_HEADING_SEPARATOR = " > "


def child_embedding_text(
    *, title: str | None, heading_path: list[str], content: str
) -> str:
    """Prefix ``content`` with the document title and the heading path.

    A small chunk does not name its document or section, so its vector alone
    misses queries that do. Example::

        Memory for AI Agents
        Retrieval > Parent-document retrieval

        It stores parents without vectors.

    The child row stores both header inputs, so the indexing backfill rebuilds
    the same text without a join. Empty header parts are left out, because a
    leading blank line would pull unrelated chunks together in vector space.
    """

    header_lines: list[str] = []
    if title and title.strip():
        header_lines.append(title.strip())

    headings = [heading.strip() for heading in heading_path if heading.strip()]
    if headings:
        header_lines.append(_HEADING_SEPARATOR.join(headings))

    if not header_lines:
        return strip_invalid_chars(content)

    return strip_invalid_chars("\n".join(header_lines) + "\n\n" + content)
