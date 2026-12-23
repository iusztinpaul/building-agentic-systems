"""The **Clean step** of the memory pipeline.

This module imports only the standard library, so that a fine-tuning pipeline
can clean its text with the same functions and no side effects. The output must
depend only on the input text, because Prefect caches the extraction task on its
inputs.

Fenced code is content. Cleaning inside a fence touches only invalid characters,
line endings and trailing whitespace.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence

_INVALID_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")

_ATX_RE = re.compile(r"^(#{1,6})[ \t]*(.*)$")
_SETEXT_H1_RE = re.compile(r"^={2,}$")
_SETEXT_H2_RE = re.compile(r"^-{2,}$")
_BLANK_RUN_RE = re.compile(r"\n{3,}")
_INTRA_LINE_WS_RE = re.compile(r"[ \t]+")

_BOILERPLATE_PHRASES = frozenset(
    {
        "accept all cookies",
        "we use cookies",
        "home",
        "menu",
        "subscribe",
        "share",
        "sign in",
        "log in",
        "thanks for reading",
        "share this post",
    }
)
_TRAILING_PUNCT = "!.,:;…"

_REPEAT_MIN_COUNT = 3
_REPEAT_MIN_LENGTH = 20

_CODE_FENCE_MARKERS = ("```", "~~~")


def clean_text(text: str) -> str:
    """Run the full **Clean step**, which is idempotent.

    The stages repeat until the text settles. Dropping a repeated heading can
    leave a ``=====`` line right under a paragraph, which then reads as that
    paragraph's underline. Only a pass that removed a line can need another, so
    the loop always ends.
    """

    cleaned = _clean_once(text)
    while (again := _clean_once(cleaned)) != cleaned:
        cleaned = again
    return cleaned


def _clean_once(text: str) -> str:
    return drop_boilerplate_lines(
        collapse_whitespace(normalize_markdown(strip_invalid_chars(text)))
    )


def strip_invalid_chars(text: str) -> str:
    """Remove control characters and lone surrogates; keep ``\\n``, ``\\r`` and ``\\t``.

    Voyage's embeddings endpoint rejects them with HTTP 400.
    """

    return _INVALID_CHARS_RE.sub("", text)


def fenced_line_flags(lines: Sequence[str]) -> list[bool]:
    """Flag every line that is inside a fenced code block or delimits one.

    The splitter uses the same scan, so that both stages agree on where code
    starts. An unclosed fence runs to the end of the document, as in CommonMark.
    """

    flags = [False] * len(lines)
    opened_at: int | None = None
    for index, line in enumerate(lines):
        if not line.strip().startswith(_CODE_FENCE_MARKERS):
            continue
        if opened_at is None:
            opened_at = index
        else:
            flags[opened_at : index + 1] = [True] * (index + 1 - opened_at)
            opened_at = None
    if opened_at is not None:
        flags[opened_at:] = [True] * (len(lines) - opened_at)
    return flags


def fenced_ranges(text: str) -> list[tuple[int, int]]:
    """Return the half-open character ranges of the fenced code blocks.

    Adjacent blocks merge into one range. Lines end at ``\\n`` alone, because
    ``str.splitlines`` also breaks at U+2028 and would disagree with
    :func:`fenced_line_flags`.
    """

    lines = re.findall(r"[^\n]*\n|[^\n]+", text)
    ranges: list[tuple[int, int]] = []
    position = 0
    run_start: int | None = None
    for line, fenced in zip(lines, fenced_line_flags(lines), strict=True):
        if fenced and run_start is None:
            run_start = position
        elif not fenced and run_start is not None:
            ranges.append((run_start, position))
            run_start = None
        position += len(line)
    if run_start is not None:
        ranges.append((run_start, position))
    return ranges


def normalize_markdown(text: str) -> str:
    """Normalise line endings, headings, trailing whitespace and blank-line runs.

    Setext headings become ATX (``Title\\n=====`` -> ``# Title``) and
    ``#Heading`` becomes ``# Heading``. An underline counts only right below
    plain text, because below a blank line it is a thematic break. It needs two
    characters, so that a lone ``-`` bullet is not an underline.
    """

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    out: list[str] = []
    previous_fenced = False
    for raw_line, fenced in zip(lines, fenced_line_flags(lines), strict=True):
        line = raw_line.rstrip()
        if fenced:
            out.append(line)
            previous_fenced = True
            continue
        previous = out[-1] if out else ""
        if previous and not previous_fenced and not previous.startswith("#"):
            if _SETEXT_H1_RE.match(line):
                out[-1] = f"# {previous}"
                continue
            if _SETEXT_H2_RE.match(line):
                out[-1] = f"## {previous}"
                continue
        atx = _ATX_RE.match(line)
        out.append(f"{atx.group(1)} {atx.group(2)}".rstrip() if atx else line)
        previous_fenced = False
    return _collapse_blank_runs("\n".join(out))


def drop_boilerplate_lines(text: str) -> str:
    """Drop cookie, navigation and Substack residue, and repeated headers or footers.

    A phrase must match the whole line, so "You should subscribe to good
    newsletters." survives. A repeated line must have ``_REPEAT_MIN_LENGTH``
    characters, so a repeated "OK" survives. Fenced lines are never dropped or
    counted. The blank runs that a dropped line leaves are collapsed to keep
    :func:`clean_text` idempotent.
    """

    lines = text.split("\n")
    stripped = [line.strip() for line in lines]
    fenced = fenced_line_flags(lines)

    counts = Counter(
        s
        for s, in_fence in zip(stripped, fenced, strict=True)
        if not in_fence and len(s) >= _REPEAT_MIN_LENGTH
    )
    repeated = {s for s, n in counts.items() if n >= _REPEAT_MIN_COUNT}

    kept = [
        line
        for line, s, in_fence in zip(lines, stripped, fenced, strict=True)
        if in_fence or (not _is_boilerplate_phrase(s) and s not in repeated)
    ]
    return _collapse_blank_runs("\n".join(kept))


def collapse_whitespace(text: str) -> str:
    """Collapse spaces and tabs inside a line to one space, outside fenced code.

    Newlines stay, because the recursive splitter cuts on paragraphs.
    """

    return _outside_fences(text, lambda part: _INTRA_LINE_WS_RE.sub(" ", part))


def _is_boilerplate_phrase(stripped_line: str) -> bool:
    return (
        stripped_line.rstrip(_TRAILING_PUNCT).strip().casefold() in _BOILERPLATE_PHRASES
    )


def _collapse_blank_runs(text: str) -> str:
    """Keep at most one blank line in a row, outside fenced code."""

    return _outside_fences(text, lambda part: _BLANK_RUN_RE.sub("\n\n", part))


def _outside_fences(text: str, rewrite: Callable[[str], str]) -> str:
    """Apply ``rewrite`` to the parts of ``text`` outside fenced code.

    The newline that ends a closing fence goes to the outside part. Otherwise a
    blank-line run would collapse differently after a fence than after a
    paragraph. ``rewrite`` must keep at least one newline of a run, so that the
    fence line still ends.
    """

    ranges = fenced_ranges(text)
    if not ranges:
        return rewrite(text)

    parts: list[str] = []
    cursor = 0
    for start, end in ranges:
        if text[end - 1] == "\n":
            end -= 1
        parts.append(rewrite(text[cursor:start]))
        parts.append(text[start:end])
        cursor = end
    parts.append(rewrite(text[cursor:]))
    return "".join(parts)
