import string

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.memory.graph.resolution import _normalize

_WORDS = st.lists(
    st.text(alphabet=string.ascii_letters + "éñü", min_size=1, max_size=6),
    max_size=4,
)
_GAPS = st.text(alphabet=" \t\n", min_size=1, max_size=3)


@given(name=st.text(max_size=30))
def test_normalising_twice_changes_nothing(name: str) -> None:
    once = _normalize(name)

    assert _normalize(once) == once


@given(words=_WORDS, gap=_GAPS, other_gap=_GAPS)
def test_case_and_spacing_variants_share_one_key(
    words: list[str], gap: str, other_gap: str
) -> None:
    variant = gap + other_gap.join(words).upper() + gap

    assert _normalize(variant) == _normalize(gap.join(words))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("\tJosé \n García ", "josé garcía"), ("   ", "")],
)
def test_accents_survive_and_blank_collapses(raw: str, expected: str) -> None:
    assert _normalize(raw) == expected
