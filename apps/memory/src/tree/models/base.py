import abc
from typing import Any, Literal

from tree.models.exceptions import ExtractionError

EmbeddingRole = Literal["query", "document"]


class BaseLLM(abc.ABC):
    @abc.abstractmethod
    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        """Send a prompt and return the parsed JSON response."""


class BaseEmbeddingModel(abc.ABC):
    @property
    @abc.abstractmethod
    def dimensions(self) -> int:
        """Length of each vector. It must match the vector index."""

    @abc.abstractmethod
    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        """Embed ``texts``, one vector per text in input order.

        ``input_type`` is the **Embedding role**. ``None`` means that both sides
        of a comparison are the same kind of text, such as two entity names.
        The role is a hint. A provider that does not support it ignores it and
        never raises, so callers can pass it to any model.
        """


def vectors_in_input_order(
    indexed: list[tuple[int, list[float]]], n_inputs: int, *, provider: str
) -> list[list[float]]:
    """Return the vectors sorted by input index, exactly one per input.

    Callers pair vectors with inputs by position, so a short or reordered
    response would write vectors onto the wrong rows. The error has no
    ``status_code``, so ``_embed_chunk_resilient`` raises it again and does not
    skip the rows.
    """

    ordered = sorted(indexed, key=lambda pair: pair[0])
    indices = [index for index, _ in ordered]
    if indices != list(range(n_inputs)):
        shown = ", ".join(map(str, indices[:10])) + (", …" if len(indices) > 10 else "")
        raise ExtractionError(
            f"{provider} returned indices [{shown}] for {n_inputs} inputs "
            f"(expected 0..{n_inputs - 1}); this batch's vectors were discarded."
        )
    return [vector for _, vector in ordered]
