"""The contract that every embedding provider returns one vector per input, in input
order, each ``dimensions`` wide.
"""

import pytest
from hypothesis import given, strategies as st

from tree.models.base import EmbeddingRole, vectors_in_input_order
from tree.models.exceptions import ExtractionError
from tree.models.fake_model import MockEmbeddingModel


@given(order=st.integers(1, 12).flatmap(lambda n: st.permutations(range(n))))
def test_vectors_follow_their_input_whatever_the_response_order(
    order: list[int],
) -> None:
    vectors = vectors_in_input_order(
        [(index, [float(index)]) for index in order], len(order), provider="p"
    )

    assert [vector[0] for vector in vectors] == sorted(order)


@given(
    n_inputs=st.integers(1, 8),
    position=st.integers(0, 7),
    corruption=st.sampled_from(["missing", "extra", "wrong index"]),
)
def test_anything_but_one_vector_per_input_is_a_provider_bug(
    n_inputs: int, position: int, corruption: str
) -> None:
    """The error has no ``status_code``, because a 400 would be bisected into skipped
    rows.
    """

    indices = list(range(n_inputs))
    if corruption == "missing":
        indices.pop(position % n_inputs)
    elif corruption == "extra":
        indices.append(position)
    else:
        indices[position % n_inputs] += 1

    with pytest.raises(ExtractionError) as exc_info:
        vectors_in_input_order(
            [(index, [0.0]) for index in indices], n_inputs, provider="p"
        )

    assert exc_info.value.status_code is None


@pytest.mark.parametrize("role", [None, "query", "document"])
async def test_mock_provider_returns_one_vector_per_text_for_every_role(
    role: EmbeddingRole | None,
) -> None:
    model = MockEmbeddingModel(dimensions=4)

    vectors = await model.embed(["hello", "world"], input_type=role)

    assert [len(vector) for vector in vectors] == [4, 4]
