from __future__ import annotations

import pytest

from tree.entities.memory import NodeType
from tree.memory.graph.resolution import CompositeResolver
from tree.models.base import BaseEmbeddingModel, EmbeddingRole


class _ScriptedEmbeddingModel(BaseEmbeddingModel):
    """Returns the scripted vector of each text and fails on any other text."""

    def __init__(self, scripted: dict[str, list[float]] | None = None) -> None:
        self._scripted = scripted or {}
        self.calls: list[list[str]] = []

    @property
    def dimensions(self) -> int:
        return 2

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._scripted[text] for text in texts]


@pytest.mark.parametrize(
    ("name", "aliases", "expected_name", "expected_stage"),
    [
        ("alice smith", {"X": ["Alice Smith"]}, "X", "alias"),
        ("alice smith", None, "Alice Smith", "exact"),
        ("alice smyth", None, "Alice Smith", "fuzzy"),
    ],
)
async def test_cheaper_stage_wins_and_skips_the_embedding_request(
    name: str,
    aliases: dict[str, list[str]] | None,
    expected_name: str,
    expected_stage: str,
) -> None:
    model = _ScriptedEmbeddingModel()

    result = await CompositeResolver(embedding_model=model).resolve(
        name,
        NodeType.PERSON,
        candidate_names=["Alice Smith"],
        existing_aliases=aliases,
    )

    assert (result.canonical_name, result.match_type) == (expected_name, expected_stage)
    assert model.calls == []


async def test_semantic_is_the_last_resort() -> None:
    model = _ScriptedEmbeddingModel(
        {"machine learning": [1.0, 0.0], "ML": [0.95, 0.05]}
    )

    result = await CompositeResolver(embedding_model=model).resolve(
        "machine learning", NodeType.PERSON, candidate_names=["ML"]
    )

    assert (result.canonical_name, result.match_type) == ("ML", "semantic")


async def test_no_stage_matching_keeps_the_original_name() -> None:
    result = await CompositeResolver(embedding_model=None).resolve(
        "alice", NodeType.PERSON, candidate_names=["xyzzy plugh"]
    )

    assert result.match_type == "none"
    assert result.canonical_name == "alice"
    assert result.confidence == 0.0


@pytest.mark.parametrize(
    ("type_strict", "existing", "expected"),
    [
        (True, {NodeType.PERSON: ["Alice"]}, "exact"),
        (True, {NodeType.PERSON: [], NodeType.OBJECT: ["Alice"]}, "none"),
        (False, {NodeType.PERSON: [], NodeType.OBJECT: ["Alice"]}, "exact"),
    ],
)
async def test_type_strict_blocks_cross_type_matches(
    type_strict: bool, existing: dict[NodeType, list[str]], expected: str
) -> None:
    resolver = CompositeResolver(embedding_model=None, type_strict=type_strict)

    results = await resolver.resolve_with_types(
        entities=[("alice", NodeType.PERSON)],
        existing_entities=existing,
        existing_aliases={},
    )

    assert [r.match_type for r in results] == [expected]


async def test_resolve_with_types_embeds_every_name_in_one_request() -> None:
    names = ["zzz qqq", "www vvv", "aaa bbb", "ccc ddd"]
    model = _ScriptedEmbeddingModel({name: [1.0, 0.0] for name in names})

    results = await CompositeResolver(embedding_model=model).resolve_with_types(
        entities=[("zzz qqq", NodeType.PERSON), ("www vvv", NodeType.PERSON)],
        existing_entities={NodeType.PERSON: ["aaa bbb", "ccc ddd"]},
        existing_aliases={},
    )

    assert [sorted(call) for call in model.calls] == [sorted(names)]
    assert [r.original_name for r in results] == ["zzz qqq", "www vvv"]
