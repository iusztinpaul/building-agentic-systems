"""Split a document into **Parent chunk**s and **Child chunk**s.

``fixed_tokens`` is a sliding token window that ignores structure. ``recursive``
cuts on headings, then paragraphs, then sentences, then tokens, and merges
adjacent pieces up to the size budget. Every chunk is a contiguous slice of the
source text, so a child is always a substring of its parent.

The output must depend only on the text and the config, because Prefect caches
the extraction task on its inputs.
"""

from __future__ import annotations

import re

import tiktoken

from tree.config.app_config import ChunkingConfig, ChunkLevelConfig
from tree.memory.rag.cleaning import fenced_ranges
from tree.memory.rag.types import ChildChunk, ParentChunk

_ENCODER = tiktoken.get_encoding("cl100k_base")

_NO_SPECIAL: tuple[str, ...] = ()

_ATX_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$", re.MULTILINE)
_PARAGRAPH_SEP_RE = re.compile(r"\n[ \t]*\n")
_SENTENCE_SEP_RE = re.compile(r"(?<=[.!?])\s+")

_Span = tuple[int, int, tuple[str, ...]]

_HEADINGS, _PARAGRAPHS, _SENTENCES, _TOKENS = range(4)
_LAST_LEVEL = _TOKENS


def split_document(text: str, config: ChunkingConfig) -> list[ParentChunk]:
    """Split ``text`` into parents that hold their children.

    A blank chunk is dropped, because its row would pollute hybrid search.
    """

    if not text.strip():
        return []

    if config.strategy == "fixed_tokens":
        parent_texts = [(content, []) for content in _fixed_window(text, config.parent)]
    else:
        parent_texts = [
            (text[start:end], list(heading_path))
            for start, end, heading_path in _recursive_spans(text, config.parent)
        ]

    parents: list[ParentChunk] = []
    for content, heading_path in parent_texts:
        if not content.strip():
            continue
        children = _split_children(content, config)
        parents.append(
            ParentChunk(
                index=len(parents),
                content=content,
                heading_path=heading_path,
                children=[
                    ChildChunk(index=index, content=child)
                    for index, child in enumerate(children)
                ],
            )
        )
    return parents


def _split_children(parent_content: str, config: ChunkingConfig) -> list[str]:
    if _token_count(parent_content) <= config.child.size:
        return [parent_content]

    if config.strategy == "fixed_tokens":
        texts = _fixed_window(parent_content, config.child)
    else:
        texts = [
            parent_content[start:end]
            for start, end, _ in _recursive_spans(parent_content, config.child)
        ]
    return [text for text in texts if text.strip()]


def _fixed_window(text: str, level: ChunkLevelConfig) -> list[str]:
    """Split ``text`` into windows of ``level.size`` tokens with ``level.overlap``.

    Each window is a slice of the source text. Decoding a token slice would emit
    U+FFFD when a boundary falls inside a character that spans several tokens. A
    window that ends inside such a character takes all of it, and then shrinks
    until it fits ``level.size``. A single character above ``level.size`` tokens
    is emitted whole.

    The next window starts at the nominal end of this one, minus the overlap. A
    shrunk window strides from its real end, because the nominal stride would
    skip the tokens it gave up. Striding every window from its real end would
    emit the tail again once per token.

    A window is empty when an earlier one already emitted its only character.
    """

    offsets = _token_char_offsets(text)
    total = len(offsets) - 1
    if total <= 0:
        return []

    chunks: list[str] = []
    start = 0
    while start < total:
        nominal_stop = min(start + level.size, total)
        stop = nominal_stop
        while (
            stop > start + 1
            and _token_count(text[offsets[start] : offsets[stop]]) > level.size
        ):
            stop -= 1
        chunk = text[offsets[start] : offsets[stop]]
        if chunk:
            chunks.append(chunk)
        stride_from = start + level.size if stop == nominal_stop else stop
        start = max(stride_from - level.overlap, start + 1)
    return chunks


def _recursive_spans(text: str, level: ChunkLevelConfig) -> list[_Span]:
    """Split ``text`` on its structure into ``(start, end, heading_path)`` spans.

    The offsets are half-open and count characters of the whole ``text``.
    """

    spans: list[_Span] = []
    _emit_range(
        text=text,
        start=0,
        end=len(text),
        heading_path=(),
        level=level,
        separator=_HEADINGS,
        out=spans,
    )
    return spans


def _emit_range(
    *,
    text: str,
    start: int,
    end: int,
    heading_path: tuple[str, ...],
    level: ChunkLevelConfig,
    separator: int,
    out: list[_Span],
) -> None:
    """Append the chunks of ``text[start:end]`` to ``out``.

    The whole recursion shares ``out``, because the overlap of a chunk reads the
    chunk emitted just before it. An oversized piece at the token level is
    emitted as it is, because no finer separator exists.
    """

    if start >= end:
        return

    pieces = _pieces(text, start, end, heading_path, separator, level.size)
    if len(pieces) < 2 and separator < _LAST_LEVEL:
        _emit_range(
            text=text,
            start=start,
            end=end,
            heading_path=pieces[0][2] if pieces else heading_path,
            level=level,
            separator=separator + 1,
            out=out,
        )
        return

    buffer: _Span | None = None
    for piece_start, piece_end, piece_path in pieces:
        oversized = _span_tokens(text, piece_start, piece_end) > level.size
        if oversized and separator < _LAST_LEVEL:
            _flush(text, buffer, out)
            buffer = None
            _emit_range(
                text=text,
                start=piece_start,
                end=piece_end,
                heading_path=piece_path,
                level=level,
                separator=separator + 1,
                out=out,
            )
            continue

        if buffer is None:
            buffer = (
                _overlap_start(text, out, piece_start, piece_end, level),
                piece_end,
                piece_path,
            )
        elif _span_tokens(text, buffer[0], piece_end) <= level.size:
            buffer = (buffer[0], piece_end, buffer[2])
        else:
            _flush(text, buffer, out)
            buffer = (
                _overlap_start(text, out, piece_start, piece_end, level),
                piece_end,
                piece_path,
            )

    _flush(text, buffer, out)


def _flush(text: str, buffer: _Span | None, out: list[_Span]) -> None:
    """Append ``buffer`` to ``out``, trimmed, unless it is blank.

    The trim happens here so that the measured text is the stored text. A
    leading space changes the token count: " retrieval" is 1 token and
    "retrieval" is 2.
    """

    if buffer is None:
        return
    start, end = _trim(text, buffer[0], buffer[1])
    if start < end:
        out.append((start, end, buffer[2]))


def _overlap_start(
    text: str,
    out: list[_Span],
    piece_start: int,
    piece_end: int,
    level: ChunkLevelConfig,
) -> int:
    """Return where a chunk starts once overlap is applied.

    The overlap counts against ``level.size``. When it does not fit, the chunk
    starts at ``piece_start`` without overlap.
    """

    if level.overlap <= 0 or not out:
        return piece_start

    previous_start, previous_end, _ = out[-1]
    if previous_end > piece_start:
        return piece_start

    offsets = _token_char_offsets(text[previous_start:previous_end])
    tail_index = max(0, len(offsets) - 1 - level.overlap)
    candidate = previous_start + offsets[tail_index]
    if candidate >= piece_start:
        return piece_start
    if _span_tokens(text, candidate, piece_end) > level.size:
        return piece_start
    return candidate


def _pieces(
    text: str,
    start: int,
    end: int,
    heading_path: tuple[str, ...],
    separator: int,
    size: int,
) -> list[_Span]:
    if separator == _HEADINGS:
        return _heading_pieces(text, start, end, heading_path)
    if separator == _PARAGRAPHS:
        return _regex_pieces(text, start, end, heading_path, _PARAGRAPH_SEP_RE)
    if separator == _SENTENCES:
        return _regex_pieces(text, start, end, heading_path, _SENTENCE_SEP_RE)
    return _token_pieces(text, start, end, heading_path, size)


def _heading_pieces(
    text: str, start: int, end: int, heading_path: tuple[str, ...]
) -> list[_Span]:
    """Return one piece per heading section, plus any text before the first heading.

    A heading path holds the headings from the top level down to the section,
    such as ``("Memory", "Parent retrieval")``. The levels of an inherited
    ``heading_path`` are unknown, so one level per entry is assumed.

    A ``#`` line inside fenced code is a comment, not a heading. The other
    separators ignore fences, because a cut inside code only moves a chunk
    boundary, while a false heading corrupts the **Contextual header** of every
    child.
    """

    window = text[start:end]
    fenced = fenced_ranges(window)
    matches = [
        match
        for match in _ATX_HEADING_RE.finditer(window)
        if not any(
            fence_start <= match.start() < fence_end
            for fence_start, fence_end in fenced
        )
    ]
    if not matches:
        return []

    stack: list[tuple[int, str]] = [
        (depth + 1, title) for depth, title in enumerate(heading_path)
    ]

    pieces: list[_Span] = []
    if window[: matches[0].start()].strip():
        pieces.append((start, start + matches[0].start(), heading_path))

    for position, match in enumerate(matches):
        piece_end = (
            matches[position + 1].start()
            if position + 1 < len(matches)
            else len(window)
        )
        heading_level = len(match.group(1))
        while stack and stack[-1][0] >= heading_level:
            stack.pop()
        stack.append((heading_level, match.group(2).strip()))
        pieces.append(
            (start + match.start(), start + piece_end, tuple(t for _, t in stack))
        )
    return pieces


def _regex_pieces(
    text: str,
    start: int,
    end: int,
    heading_path: tuple[str, ...],
    separator: re.Pattern[str],
) -> list[_Span]:
    """Cut after each separator match, so that a piece keeps its trailing whitespace."""

    window = text[start:end]
    cuts = [match.end() for match in separator.finditer(window)]
    if not cuts:
        return []

    pieces: list[_Span] = []
    previous = 0
    for cut in cuts:
        if cut > previous:
            pieces.append((start + previous, start + cut, heading_path))
            previous = cut
    if previous < len(window):
        pieces.append((start + previous, end, heading_path))
    return pieces


def _token_pieces(
    text: str, start: int, end: int, heading_path: tuple[str, ...], size: int
) -> list[_Span]:
    """Cut the range into windows of at most ``size`` tokens, on character boundaries.

    A window shrinks until its text encodes to ``size`` tokens, because a cut
    inside a word can add a token.
    """

    offsets = _token_char_offsets(text[start:end])
    token_total = len(offsets) - 1
    pieces: list[_Span] = []
    cursor = 0
    while cursor < token_total:
        stop = min(cursor + size, token_total)
        while (
            stop > cursor + 1
            and _span_tokens(text, start + offsets[cursor], start + offsets[stop])
            > size
        ):
            stop -= 1
        pieces.append((start + offsets[cursor], start + offsets[stop], heading_path))
        cursor = stop
    return pieces


def _token_count(text: str) -> int:
    """Count tokens, and read special tokens as plain text.

    A scraped text can contain ``<|endoftext|>``, on which tiktoken raises by
    default.
    """

    return len(_ENCODER.encode(text, disallowed_special=_NO_SPECIAL))


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _span_tokens(text: str, start: int, end: int) -> int:
    """Count the tokens of the trimmed span, which is the text that is stored."""

    trimmed_start, trimmed_end = _trim(text, start, end)
    return _token_count(text[trimmed_start:trimmed_end])


def _token_char_offsets(text: str) -> list[int]:
    """Return the character offset of every token boundary, ``len(tokens) + 1`` in all.

    A character can span several tokens. A boundary inside a character moves
    forward to the next one, so that every offset is a valid slice index.
    Offsets can therefore repeat, and a window between two equal offsets has no
    text. ``consumed`` stays the true byte count, because counting on from a
    moved boundary would drift further with each such character.
    """

    tokens = _ENCODER.encode(text, disallowed_special=_NO_SPECIAL)
    char_at_byte: dict[int, int] = {}
    byte_position = 0
    for char_index, char in enumerate(text):
        char_at_byte[byte_position] = char_index
        byte_position += len(char.encode("utf-8"))
    char_at_byte[byte_position] = len(text)

    offsets = [0]
    consumed = 0
    for token_bytes in _ENCODER.decode_tokens_bytes(tokens):
        consumed = min(consumed + len(token_bytes), byte_position)
        boundary = consumed
        while boundary not in char_at_byte:
            boundary += 1
        offsets.append(char_at_byte[boundary])
    return offsets
