"""Unit tests for the two-level splitter (``tree.memory.rag.chunking``)."""

from __future__ import annotations

from typing import Any

import pytest
import tiktoken
from hypothesis import example, given, settings
from hypothesis import strategies as st

from tree.config.app_config import ChunkingConfig
from tree.memory.rag.chunking import split_document

_STRATEGIES = ["fixed_tokens", "recursive"]
_ENCODER = tiktoken.get_encoding("cl100k_base")

_HEADED_TEXT = "# A\n\npara1\n\n## B\n\npara2\n\n# C\n\npara3"
_EMOJI_TEXT = "🧠" * 60
_CJK_TEXT = "人工知能はメモリを必要とします。RAG と GraphRAG は別のモードです。" * 4

_words = st.lists(
    st.sampled_from(["memory", "agent", "ontology", "graph", "naïve", "🧠", "知識"]),
    min_size=1,
    max_size=25,
).map(" ".join)
_blocks = st.one_of(
    st.builds("{} {}".format, st.sampled_from(["#", "##", "###"]), _words),
    st.lists(_words, min_size=1, max_size=3).map(lambda parts: ". ".join(parts) + "."),
    _words.map("```\n# {}\n```".format),
    st.text(alphabet="🧠é人工 .\n\ta<|>", max_size=30),
)
_documents = st.lists(_blocks, max_size=6).map("\n\n".join)


@st.composite
def _budgets(draw: st.DrawFn, *, overlap: bool) -> dict[str, dict[str, int]]:
    parent_size = draw(st.integers(5, 80))
    child_size = draw(st.integers(4, parent_size - 1))
    return {
        "parent": {
            "size": parent_size,
            "overlap": draw(st.integers(0, parent_size // 4)) if overlap else 0,
        },
        "child": {
            "size": child_size,
            "overlap": draw(st.integers(0, child_size // 4)) if overlap else 0,
        },
    }


def _config(
    *,
    strategy: str = "recursive",
    parent_size: int = 4096,
    parent_overlap: int = 0,
    child_size: int = 256,
    child_overlap: int = 0,
) -> ChunkingConfig:
    return ChunkingConfig(
        strategy=strategy,
        parent={"size": parent_size, "overlap": parent_overlap},
        child={"size": child_size, "overlap": child_overlap},
    )


def _ntok(text: str) -> int:
    return len(_ENCODER.encode(text, disallowed_special=()))


def _without_whitespace(text: str) -> str:
    return "".join(text.split())


class TestSplitProperties:
    @pytest.mark.parametrize("strategy", _STRATEGIES)
    @given(text=_documents, budgets=_budgets(overlap=True))
    @example(
        text=_EMOJI_TEXT, budgets={"parent": {"size": 5}, "child": {"size": 4}}
    ).via("each emoji is three tokens")
    @example(
        text=_CJK_TEXT, budgets={"parent": {"size": 20}, "child": {"size": 8}}
    ).via("token boundaries land inside characters")
    @settings(max_examples=60, deadline=None)
    def test_chunks_are_bounded_indexed_slices_of_their_source(
        self, strategy: str, text: str, budgets: dict[str, Any]
    ) -> None:
        config = ChunkingConfig(strategy=strategy, **budgets)

        parents = split_document(text, config)

        assert bool(parents) == bool(text.strip())
        assert [parent.index for parent in parents] == list(range(len(parents)))
        for parent in parents:
            assert parent.content.strip()
            assert parent.content in text
            assert _ntok(parent.content) <= config.parent.size
            assert parent.children
            assert [child.index for child in parent.children] == list(
                range(len(parent.children))
            )
            for child in parent.children:
                assert child.content.strip()
                assert child.content in parent.content
                assert _ntok(child.content) <= config.child.size

    @pytest.mark.parametrize("strategy", _STRATEGIES)
    @given(text=_documents, budgets=_budgets(overlap=False))
    @settings(max_examples=60, deadline=None)
    def test_without_overlap_both_levels_reassemble_the_text(
        self, strategy: str, text: str, budgets: dict[str, Any]
    ) -> None:
        parents = split_document(text, ChunkingConfig(strategy=strategy, **budgets))

        joined = "".join(parent.content for parent in parents)
        assert _without_whitespace(joined) == _without_whitespace(text)
        for parent in parents:
            children = "".join(child.content for child in parent.children)
            assert _without_whitespace(children) == _without_whitespace(parent.content)

    @pytest.mark.parametrize("strategy", _STRATEGIES)
    def test_a_character_over_the_budget_is_kept_whole(self, strategy: str) -> None:
        parents = split_document(
            _EMOJI_TEXT, _config(strategy=strategy, parent_size=5, child_size=2)
        )

        children = [child.content for parent in parents for child in parent.children]
        assert children == list(_EMOJI_TEXT)


class TestFixedTokensStrategy:
    def test_overlapping_windows_stop_once_the_text_is_covered(self) -> None:
        """One extra window per remaining token would repeat the tail instead."""

        words = [f" {number}" for number in range(100, 225)]
        text = "".join(words)
        assert _ntok(text) == 250

        parents = split_document(
            text,
            _config(
                strategy="fixed_tokens",
                parent_size=100,
                parent_overlap=20,
                child_size=40,
            ),
        )

        assert [parent.content for parent in parents] == [
            "".join(words[start : start + 50]) for start in (0, 40, 80, 120)
        ]

    def test_headings_are_ignored(self) -> None:
        parents = split_document(
            _HEADED_TEXT, _config(strategy="fixed_tokens", parent_size=8, child_size=4)
        )

        assert len(parents) > 1
        assert all(parent.heading_path == [] for parent in parents)


class TestRecursiveHeadingPaths:
    def test_each_section_carries_its_heading_stack(self) -> None:
        parents = split_document(
            "preamble prose\n\n" + _HEADED_TEXT, _config(parent_size=8, child_size=4)
        )

        assert [
            (parent.content.splitlines()[0], parent.heading_path) for parent in parents
        ] == [
            ("preamble prose", []),
            ("# A", ["A"]),
            ("## B", ["A", "B"]),
            ("# C", ["C"]),
        ]

    def test_merged_sections_report_the_first_path(self) -> None:
        parents = split_document(_HEADED_TEXT, _config())

        assert [parent.heading_path for parent in parents] == [["A"]]

    @pytest.mark.parametrize(
        ("tail", "expected"),
        [
            ("```bash\n# not a heading\nls\n```\n\n# Second\n\nbody two.", "Second"),
            ("~~~\n# not a heading\nls\n~~~\n\n# Second\n\nbody two.", "Second"),
            ("```\n# not a heading\nstill code\n\n# nor this one", None),
        ],
        ids=["backticks", "tildes", "unclosed-runs-to-the-end"],
    )
    def test_hash_lines_inside_a_fence_are_not_headings(
        self, tail: str, expected: str | None
    ) -> None:
        parents = split_document(
            f"# First\n\nbody words here.\n\n{tail}",
            _config(parent_size=12, child_size=4),
        )

        paths = {tuple(parent.heading_path) for parent in parents}
        assert paths == {("First",)} | ({(expected,)} if expected else set())


class TestRecursiveSeparatorLadder:
    @pytest.mark.parametrize("separator", ["\n\n", " "], ids=["paragraph", "sentence"])
    def test_cuts_at_the_coarsest_boundary_that_exists(self, separator: str) -> None:
        sentences = ["alpha beta gamma delta.", "epsilon zeta eta theta."]

        parents = split_document(
            separator.join(sentences), _config(parent_size=8, child_size=4)
        )

        assert [parent.content for parent in parents] == sentences

    def test_overlap_repeats_the_previous_tail(self) -> None:
        parents = split_document(
            "alpha beta gamma delta. epsilon zeta eta theta.",
            _config(parent_size=10, parent_overlap=3, child_size=4),
        )

        assert len(parents) == 2
        carried, _, rest = parents[1].content.partition("epsilon")
        assert carried.strip()
        assert parents[0].content.endswith(carried.strip())
        assert rest == " zeta eta theta."
