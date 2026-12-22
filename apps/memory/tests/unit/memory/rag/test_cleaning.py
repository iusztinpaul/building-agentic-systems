"""Unit tests for the Clean step (``tree.memory.rag.cleaning``)."""

from __future__ import annotations

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from tree.memory.rag.cleaning import (
    clean_text,
    collapse_whitespace,
    drop_boilerplate_lines,
    normalize_markdown,
    strip_invalid_chars,
)

_FENCED_BODY = (
    "#comment\n"
    "def loop():\n"
    "    if True:\n"
    '        return  "x"\n'
    "\n"
    "\n"
    "def other():\n"
    "    pass\n"
)

_lines = st.one_of(
    st.sampled_from(
        [
            "",
            "Title",
            "=====",
            "-----",
            "#Heading",
            "## Heading",
            "Subscribe",
            "sign  in",
            "Copyright  ACME 2026!!",
            "Thanks for reading!",
            "  Menu  ",
            "- item",
            "a   b\t\tc",
            "    indented  code",
            "#",
            "Copyright ACME 2026!!",
            "```python",
            "```",
            "~~~",
            "nul\x00 and \ud800 surrogate",
        ]
    ),
    st.text(alphabet="ab #=-\t`", max_size=8),
)
_raw_documents = st.builds(
    lambda newline, lines: newline.join(lines),
    st.sampled_from(["\n", "\r\n", "\r"]),
    st.lists(_lines, max_size=12),
)


class TestStripInvalidChars:
    """The embeddings endpoint rejects these characters with HTTP 400."""

    def test_strips_each_invalid_class_and_keeps_legitimate_text(self) -> None:
        kept = "café “smart” \U0001f600\ta\nb"

        assert strip_invalid_chars(f"x\x00\x07\x0b\x1f\x7f\x80\x9f\ud800{kept}") == (
            f"x{kept}"
        )


class TestNormalizeMarkdown:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Title\n=====\n\ntext\r\nmore\rend", "# Title\n\ntext\nmore\nend"),
            ("Sub\n-----\nbody", "## Sub\nbody"),
            ("text\n\n-----\n\nmore", "text\n\n-----\n\nmore"),
            ("#Heading", "# Heading"),
            ("## Heading", "## Heading"),
            ("a\n\n\n\n\n\nb", "a\n\nb"),
            ("a   \nb\t\n", "a\nb\n"),
        ],
        ids=[
            "setext-h1-and-line-endings",
            "setext-h2",
            "thematic-break-is-not-a-heading",
            "atx-gains-its-space",
            "atx-unchanged",
            "blank-run",
            "trailing-whitespace",
        ],
    )
    def test_rewrites_prose(self, raw: str, expected: str) -> None:
        assert normalize_markdown(raw) == expected


class TestDropBoilerplateLines:
    @pytest.mark.parametrize(
        "line", ["Accept all cookies", "Thanks for reading!", "  subscribe  "]
    )
    def test_drops_a_line_that_is_only_a_boilerplate_phrase(self, line: str) -> None:
        assert drop_boilerplate_lines(f"Intro\n{line}\nBody") == "Intro\nBody"

    def test_keeps_a_sentence_that_contains_a_phrase(self) -> None:
        text = "You should subscribe to good newsletters."

        assert drop_boilerplate_lines(text) == text

    @pytest.mark.parametrize(
        ("line", "times", "dropped"),
        [
            ("Copyright ACME 2026!!", 3, True),
            ("Copyright ACME 2026!!", 2, False),
            ("hello", 3, False),
        ],
        ids=["footer", "twice-is-content", "short-line"],
    )
    def test_drops_long_lines_repeated_like_a_footer(
        self, line: str, times: int, dropped: bool
    ) -> None:
        text = "\n".join(f"{line}\nparagraph {i}" for i in range(times))
        body = "\n".join(f"paragraph {i}" for i in range(times))

        assert drop_boilerplate_lines(text) == (body if dropped else text)


class TestCollapseWhitespace:
    def test_collapses_space_and_tab_runs_but_not_newlines(self) -> None:
        assert collapse_whitespace("a   b\t\tc\n\nd") == "a b c\n\nd"


class TestCleanText:
    @given(raw=_raw_documents)
    @example(raw="text\n" + "# Copyright ACME 2026!!\n=====\n\n" * 3)
    @example(raw="=\u2028```\n =\n==")
    @settings(max_examples=300)
    def test_is_idempotent(self, raw: str) -> None:
        once = clean_text(raw)

        assert clean_text(once) == once

    def test_applies_every_stage(self) -> None:
        raw = "Title\r\n=====\r\nSubscribe\r\nBo\x00dy   text"

        assert clean_text(raw) == "# Title\nBody text"


class TestFencedCodeBlocks:
    """Code is content: only prose around a fence may be rewritten."""

    def test_code_survives_and_the_prose_around_it_is_cleaned(self) -> None:
        cleaned = clean_text(
            f"#Heading\n\nProse   text.\n\n```python\n{_FENCED_BODY}```\n\n\n\n"
            "Closing   prose."
        )

        assert cleaned == (
            f"# Heading\n\nProse text.\n\n```python\n{_FENCED_BODY}```\n\n"
            "Closing prose."
        )

    @pytest.mark.parametrize(
        "body",
        [
            "Title\n=====\n",
            "        raise ValueError(message)\n" * 3,
            "Subscribe\n",
        ],
        ids=["setext-underline", "repeated-line", "boilerplate-phrase"],
    )
    @pytest.mark.parametrize("closing", ["```\n", ""], ids=["closed", "unclosed"])
    def test_prose_rules_do_not_apply_inside_a_fence(
        self, body: str, closing: str
    ) -> None:
        text = f"```\n{body}{closing}"

        assert clean_text(text) == text
