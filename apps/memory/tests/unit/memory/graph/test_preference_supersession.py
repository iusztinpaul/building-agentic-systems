from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pymongo.asynchronous.collection import AsyncCollection

from tree.entities.memory import (
    MemoryEntry,
    NodeType,
    build_node_id,
    from_stored_vector,
)
from tree.memory.graph.preference_supersession import (
    SupersessionDecision,
    canonicalize_preference_names,
    resolve_supersessions,
    slugify,
    write_self_has_preference_edges,
)
from tree.memory.graph.types import (
    ChunkedDocument,
    ExtractedNode,
    ExtractionResult,
    RawExtraction,
)
from tree.memory.rag.embedding_text import entity_embedding_text
from tree.models.base import BaseEmbeddingModel, BaseLLM, EmbeddingRole

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_VECTOR = [0.5, 0.25, 0.125]


class _FakeEmbedding(BaseEmbeddingModel):
    """Returns ``_VECTOR`` and records what was sent."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], EmbeddingRole | None]] = []

    @property
    def dimensions(self) -> int:
        return len(_VECTOR)

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        self.calls.append((list(texts), input_type))
        return [list(_VECTOR) for _ in texts]


class _FakeJudge(BaseLLM):
    """Gives every pair the same verdict and records the prompts."""

    def __init__(self, *, contradiction: bool) -> None:
        self._verdict = {"is_contradiction": contradiction, "confidence": 0.9}
        self.prompts: list[str] = []

    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        self.prompts.append(prompt)
        return self._verdict


@pytest.fixture
def user_id() -> PydanticObjectId:
    return PydanticObjectId()


@pytest.fixture
def collection() -> AsyncCollection:
    return MemoryEntry.get_pymongo_collection()


def _raw(*nodes: ExtractedNode) -> RawExtraction:
    return RawExtraction(
        document_id="doc",
        source_uri="https://example.com/doc",
        chunked=ChunkedDocument(
            document_id="doc", source_uri="https://example.com/doc", source_type="file"
        ),
        extracted=ExtractionResult(nodes=list(nodes)),
    )


def _preference(statement: str, category: str = "ui") -> ExtractedNode:
    return ExtractedNode(
        name=slugify(statement),
        type=NodeType.PREFERENCE,
        properties={"statement": statement, "category": category},
    )


def _fact(subject: str, predicate: str, object_: str) -> ExtractedNode:
    return ExtractedNode(
        name=f"{subject}-{predicate}-{object_}",
        type=NodeType.FACT,
        properties={"subject": subject, "predicate": predicate, "object": object_},
    )


async def _seed(
    user_id: PydanticObjectId,
    node: ExtractedNode,
    *,
    created_at: datetime = _NOW - timedelta(days=1),
    valid_until: datetime | None = None,
) -> str:
    row = await MemoryEntry(
        id=build_node_id(user_id, node.type, node.name),
        user_id=user_id,
        kind="node",
        type=node.type,
        name=node.name,
        properties=node.properties,
        valid_until=valid_until,
        created_at=created_at,
        updated_at=created_at,
    ).insert()
    return row.id


async def _resolve(
    collection: AsyncCollection,
    user_id: PydanticObjectId,
    node: ExtractedNode,
    judge: _FakeJudge,
    embedding: _FakeEmbedding | None = None,
) -> list[SupersessionDecision]:
    return await resolve_supersessions(
        database=collection.database,
        user_id=user_id,
        llm=judge,
        embedding_model=embedding or _FakeEmbedding(),
        raws=[_raw(node)],
        now=_NOW,
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (_preference("prefers dark mode"), _preference("prefers light mode")),
        (_fact("earth", "orbits", "sun"), _fact("earth", "orbits", "mars")),
    ],
    ids=["preference", "fact"],
)
async def test_contradiction_closes_the_old_row_and_links_the_new_one(
    collection: AsyncCollection,
    user_id: PydanticObjectId,
    old: ExtractedNode,
    new: ExtractedNode,
) -> None:
    old_id = await _seed(user_id, old)
    new_id = build_node_id(user_id, new.type, new.name)

    (decision,) = await _resolve(
        collection, user_id, new, _FakeJudge(contradiction=True)
    )

    assert (decision.old_node_id, decision.new_node_id) == (old_id, new_id)
    old_row = await MemoryEntry.get(old_id)
    new_row = await MemoryEntry.get(new_id)
    assert old_row.valid_until == _NOW
    assert (new_row.valid_from, new_row.valid_until) == (_NOW, None)
    assert new_row.user_id == user_id
    assert new_row.properties == new.properties
    assert new_row.embedding == _VECTOR
    edge = await collection.find_one({"user_id": user_id, "kind": "edge"})
    assert edge["type"] == "superseded_by"
    assert (edge["source_node_id"], edge["target_node_id"]) == (new_id, old_id)
    assert edge["properties"]["judge_confidence"] == 0.9


async def test_paraphrase_writes_nothing(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    old_id = await _seed(user_id, _preference("prefers python"))
    judge = _FakeJudge(contradiction=False)

    decisions = await _resolve(
        collection, user_id, _preference("really likes python"), judge
    )

    assert len(judge.prompts) == 1
    assert decisions == []
    rows = await collection.find({"user_id": user_id}).to_list()
    assert [(row["_id"], row["valid_until"]) for row in rows] == [(old_id, None)]


async def test_only_current_rows_of_the_same_user_and_category_are_judged(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    incoming = _preference("prefers light mode")
    await _seed(user_id, incoming)
    await _seed(user_id, _preference("prefers tea", category="food"))
    await _seed(user_id, _preference("prefers dark mode"), valid_until=_NOW)
    await _seed(PydanticObjectId(), _preference("prefers dark mode"))
    judge = _FakeJudge(contradiction=True)

    decisions = await _resolve(collection, user_id, incoming, judge)

    assert decisions == []
    assert judge.prompts == []


async def test_only_facts_with_the_same_subject_and_predicate_are_judged(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    await _seed(user_id, _fact("moon", "orbits", "earth"))
    await _seed(user_id, _fact("earth", "is", "round"))
    judge = _FakeJudge(contradiction=True)

    decisions = await _resolve(
        collection, user_id, _fact("earth", "orbits", "sun"), judge
    )

    assert decisions == []
    assert judge.prompts == []


async def test_a_fact_without_an_object_is_skipped(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    await _seed(user_id, _fact("paul", "lives_in", "Paris"))
    judge = _FakeJudge(contradiction=True)

    assert (
        await _resolve(collection, user_id, _fact("paul", "lives_in", ""), judge) == []
    )
    assert judge.prompts == []


@pytest.mark.parametrize(
    ("contradiction", "expected_judged"),
    [(False, ["x0", "x1", "x2"]), (True, ["x0"])],
    ids=["capped", "stops-at-first-contradiction"],
)
async def test_the_most_recent_candidates_are_judged_first_up_to_the_cap(
    collection: AsyncCollection,
    user_id: PydanticObjectId,
    monkeypatch: pytest.MonkeyPatch,
    contradiction: bool,
    expected_judged: list[str],
) -> None:
    monkeypatch.setenv("TREE_EXTRACTION__DEDUP__SUPERSESSION_CANDIDATE_CAP", "3")
    for age in (4, 0, 2, 1, 3):
        await _seed(
            user_id,
            _preference(f"prefers x{age}"),
            created_at=_NOW - timedelta(days=age),
        )
    judge = _FakeJudge(contradiction=contradiction)

    await _resolve(collection, user_id, _preference("prefers y"), judge)

    assert len(judge.prompts) == len(expected_judged)
    for prompt, statement in zip(judge.prompts, expected_judged, strict=True):
        assert f"prefers {statement}" in prompt


async def test_the_embedded_statement_is_sanitised_like_the_indexing_backfill(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    """A re-embed of the stored row must send the same text, or its vector drifts."""

    await _seed(user_id, _preference("prefers dark mode"))
    node = _preference("  prefers light\x00 mode\x0c  ")
    embedding = _FakeEmbedding()

    (decision,) = await _resolve(
        collection, user_id, node, _FakeJudge(contradiction=True), embedding
    )

    assert embedding.calls == [(["prefers light mode"], "document")]
    row = await collection.find_one({"_id": decision.new_node_id})
    assert row["properties"] == node.properties
    assert from_stored_vector(row["embedding"]) == _VECTOR
    assert entity_embedding_text(row) == "prefers light mode"


async def test_a_blank_statement_is_superseded_without_a_vector(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    """A missing ``embedding`` is what the indexing backfill picks up later."""

    await _seed(user_id, _preference("prefers dark mode"))
    node = _preference("\x00 \x00")
    node.name = "malformed"
    embedding = _FakeEmbedding()

    (decision,) = await _resolve(
        collection, user_id, node, _FakeJudge(contradiction=True), embedding
    )

    assert embedding.calls == []
    row = await collection.find_one({"_id": decision.new_node_id})
    assert "embedding" not in row


async def test_every_preference_gets_one_has_edge_from_the_user(
    collection: AsyncCollection, user_id: PydanticObjectId
) -> None:
    preferences = [_preference("prefers dark mode"), _preference("prefers tea", "food")]
    raw = _raw(*preferences, ExtractedNode(name="alice", type=NodeType.PERSON))

    for _ in range(2):
        await write_self_has_preference_edges(
            database=collection.database, user_id=user_id, raws=[raw]
        )

    edges = await collection.find({"user_id": user_id}).to_list()
    self_id = build_node_id(user_id, NodeType.PERSON, "self")
    assert {(e["type"], e["source_node_id"], e["target_node_id"]) for e in edges} == {
        ("has", self_id, build_node_id(user_id, NodeType.PREFERENCE, node.name))
        for node in preferences
    }
    assert len(edges) == 2


@given(text=st.text(max_size=60), max_len=st.integers(5, 40))
def test_slug_is_short_stable_kebab_case(text: str, max_len: int) -> None:
    slug = slugify(text, max_len=max_len)

    assert len(slug) <= max_len
    assert slugify(slug, max_len=max_len) == slug
    assert slug == "" or all(word and "_" not in word for word in slug.split("-"))
    slug.encode("utf-8")


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("любит dark mode", "ненавидит dark mode"),
        ("喜欢深色模式", "喜欢浅色模式"),
        ("か", "が"),
        ("की", "कु"),
        ("loves 🍎", "loves 🍊"),
    ],
)
def test_statements_that_differ_outside_ascii_get_different_slugs(
    one: str, other: str
) -> None:
    """The slug is the row's ``_id``, so equal slugs overwrite each other."""

    assert slugify(one) != slugify(other)


@pytest.mark.parametrize(
    ("text", "max_len", "expected"),
    [
        ("Prefers DARK   Mode, for editors!", 80, "prefers-dark-mode-for-editors"),
        ("--I love café--", 80, "i-love-cafe"),
        ("don’t use em—dashes", 80, "dont-use-emdashes"),
        ("Любит DARK mode", 80, "любит-dark-mode"),
        ("lone \ud800 surrogate", 80, "lone-surrogate"),
        ("prefers extremely long words", 20, "prefers-extremely"),
    ],
)
def test_slug_examples(text: str, max_len: int, expected: str) -> None:
    assert slugify(text, max_len=max_len) == expected


def test_preferences_are_renamed_after_their_statement() -> None:
    nodes = [
        ExtractedNode(
            name="Dark Mode!",
            type=NodeType.PREFERENCE,
            properties={"statement": "prefers dark mode"},
        ),
        ExtractedNode(name="No Statement", type=NodeType.PREFERENCE),
        ExtractedNode(
            name="Alice Smith",
            type=NodeType.PERSON,
            properties={"statement": "not a preference"},
        ),
    ]

    canonicalize_preference_names([_raw(*nodes)])

    assert [n.name for n in nodes] == [
        "prefers-dark-mode",
        "No Statement",
        "Alice Smith",
    ]
