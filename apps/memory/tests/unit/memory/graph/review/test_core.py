"""Unit tests for the duplicate-review module (``tree.memory.graph.review.core``).

Pure logic (the :func:`_decide_winner` tiebreaker, the result shapes, the
``limit <= 0`` short-circuit, the confirm's ``sources`` provenance) runs on
fakes. The Mongo paths — :func:`find_pending_duplicates`,
:func:`get_same_as_cluster` and :func:`review_duplicate` — run against the
real test MongoDB, one fresh tenant per test.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from bson import ObjectId

from tree.entities.memory import (
    MEMORY_COLLECTION,
    EdgeType,
    MemoryEntry,
    NodeType,
    build_edge_id,
)
from tree.memory.graph.review.core import (
    _decide_winner,
    _handle_confirm,
    find_pending_duplicates,
    get_same_as_cluster,
    review_duplicate,
)
from tree.memory.graph.review.types import (
    MergeStrategy,
    PendingDuplicate,
    ReviewDecision,
    ReviewResult,
)


_NOW = datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC)
_USER_ID = PydanticObjectId()


# ---------------------------------------------------------------------------
# _decide_winner — tiebreaker
# ---------------------------------------------------------------------------


class TestDecideWinner:
    def test_older_created_at_wins(self) -> None:
        older = {
            "_id": "person:b",
            "created_at": _NOW - timedelta(days=2),
            "confidence": 0.5,
        }
        newer = {
            "_id": "person:a",
            "created_at": _NOW,
            "confidence": 0.99,
        }

        winner, loser = _decide_winner(older, newer)

        # Assert — older wins despite lower confidence and later _id.
        assert winner["_id"] == "person:b"
        assert loser["_id"] == "person:a"

    def test_higher_confidence_wins_on_created_at_tie(self) -> None:
        low = {"_id": "person:a", "created_at": _NOW, "confidence": 0.5}
        high = {"_id": "person:b", "created_at": _NOW, "confidence": 0.9}

        winner, loser = _decide_winner(low, high)

        assert winner["_id"] == "person:b"
        assert loser["_id"] == "person:a"

    def test_lex_id_wins_on_full_tie(self) -> None:
        a = {"_id": "person:alice", "created_at": _NOW, "confidence": 0.8}
        b = {"_id": "person:bob", "created_at": _NOW, "confidence": 0.8}

        winner, loser = _decide_winner(b, a)

        # Assert — "person:alice" < "person:bob" lexicographically.
        assert winner["_id"] == "person:alice"
        assert loser["_id"] == "person:bob"

    def test_missing_created_at_falls_through_to_confidence(self) -> None:
        # Arrange — neither side has created_at.
        a = {"_id": "person:a", "confidence": 0.7}
        b = {"_id": "person:b", "confidence": 0.4}

        winner, loser = _decide_winner(a, b)

        assert winner["_id"] == "person:a"
        assert loser["_id"] == "person:b"


# ---------------------------------------------------------------------------
# Dataclass shapes
# ---------------------------------------------------------------------------


class TestPendingDuplicate:
    def test_constructs_with_all_fields(self) -> None:
        p = PendingDuplicate(
            source_node_id="person:a",
            target_node_id="person:b",
            source_name="alice",
            target_name="alice smith",
            entity_type=NodeType.PERSON,
            similarity_score=0.92,
            match_type="embedding",
            flagged_at=_NOW,
            edge_id="person:a|same_as|person:b",
        )

        assert p.entity_type is NodeType.PERSON
        assert p.match_type == "embedding"
        assert p.flagged_at == _NOW

    def test_is_frozen(self) -> None:
        p = PendingDuplicate(
            source_node_id="person:a",
            target_node_id="person:b",
            source_name="a",
            target_name="b",
            entity_type=NodeType.PERSON,
            similarity_score=0.9,
            match_type="embedding",
            flagged_at=_NOW,
            edge_id="e",
        )

        with pytest.raises(Exception):  # FrozenInstanceError ≤ Exception
            p.source_node_id = "person:c"  # type: ignore[misc]


class TestReviewResult:
    def test_confirm_shape(self) -> None:
        r = ReviewResult(
            decision=ReviewDecision.CONFIRM,
            winner_node_id="person:a",
            loser_node_id="person:b",
            applied_strategy=MergeStrategy.KEEP_PRIMARY,
            edges_transferred=5,
            same_as_edge_id="person:a|same_as|person:b",
        )

        assert r.decision is ReviewDecision.CONFIRM
        assert r.edges_transferred == 5

    def test_reject_shape(self) -> None:
        r = ReviewResult(
            decision=ReviewDecision.REJECT,
            winner_node_id=None,
            loser_node_id=None,
            applied_strategy=None,
            edges_transferred=0,
            same_as_edge_id="person:a|same_as|person:b",
        )

        assert r.winner_node_id is None
        assert r.applied_strategy is None


# ---------------------------------------------------------------------------
# find_pending_duplicates — short-circuit on non-positive limit
# ---------------------------------------------------------------------------


class TestFindPendingDuplicatesShortCircuit:
    async def test_zero_limit_returns_empty_without_db_call(self, mocker) -> None:
        database = mocker.MagicMock()
        # Sentry: if the function touches the database at all, this AsyncMock
        # would surface in the call record.
        collection = mocker.MagicMock()
        collection.aggregate = AsyncMock()
        database.__getitem__.return_value = collection

        result = await find_pending_duplicates(database, user_id=_USER_ID, limit=0)

        assert result == []
        collection.aggregate.assert_not_called()

    async def test_negative_limit_returns_empty_without_db_call(self, mocker) -> None:
        database = mocker.MagicMock()
        collection = mocker.MagicMock()
        collection.aggregate = AsyncMock()
        database.__getitem__.return_value = collection

        result = await find_pending_duplicates(database, user_id=_USER_ID, limit=-5)

        assert result == []
        collection.aggregate.assert_not_called()


# ---------------------------------------------------------------------------
# _handle_confirm — the winner's ``sources`` provenance
# ---------------------------------------------------------------------------


_WINNER_ID = "person:alice"
_LOSER_ID = "person:alyce"
_SAME_AS_ID = f"{_LOSER_ID}|same_as|{_WINNER_ID}"


def _confirm_collection(loser_sources: list[ObjectId]) -> MagicMock:
    """A collection holding an older winner and a newer loser (the tiebreak)."""

    rows = {
        _WINNER_ID: {
            "_id": _WINNER_ID,
            "type": "person",
            "name": "alice",
            "sources": [ObjectId()],
            "created_at": _NOW - timedelta(days=1),
        },
        _LOSER_ID: {
            "_id": _LOSER_ID,
            "type": "person",
            "name": "alyce",
            "sources": loser_sources,
            "created_at": _NOW,
        },
    }
    collection = MagicMock(name="memory")
    collection.find_one = AsyncMock(side_effect=lambda query: rows.get(query["_id"]))
    collection.update_one = AsyncMock()
    return collection


async def _confirm(mocker: Any, collection: MagicMock) -> None:
    mocker.patch(
        "tree.memory.graph.review.core._transfer_edges",
        new=AsyncMock(return_value=0),
    )
    await _handle_confirm(
        collection=collection,
        user_id=_USER_ID,
        edge_doc={"source_node_id": _LOSER_ID, "target_node_id": _WINNER_ID},
        edge_id=_SAME_AS_ID,
        current_status="pending",
        reviewed_by="tester",
        merge_strategy=MergeStrategy.KEEP_PRIMARY,
        now=_NOW,
    )


def _winner_sources_unions(collection: MagicMock) -> list[list[Any]]:
    """Every list unioned into the winner's ``sources``, in write order."""

    unions = []
    for call in collection.update_one.call_args_list:
        query, update = call.args[0], call.args[1]
        if query["_id"] != _WINNER_ID or "sources" not in update[0]["$set"]:
            continue
        expr = update[0]["$set"]["sources"]
        set_union = expr["$slice"][0] if "$slice" in expr else expr
        unions.append(set_union["$setUnion"][1])
    return unions


class TestConfirmMergeProvenance:
    async def test_winner_gains_every_loser_source_as_an_objectid(self, mocker) -> None:
        doc_a, doc_b = ObjectId(), ObjectId()
        collection = _confirm_collection(loser_sources=[doc_a, doc_b])

        await _confirm(mocker, collection)

        # Assert: the strategy unions the first, the post-merge $setUnion all of
        # them — ObjectIds, exactly as Mongo returned them.
        unions = _winner_sources_unions(collection)
        assert unions == [[doc_a], [doc_a, doc_b]]
        assert all(isinstance(source, ObjectId) for union in unions for source in union)

    async def test_a_loser_without_sources_adds_no_provenance(self, mocker) -> None:
        collection = _confirm_collection(loser_sources=[])

        await _confirm(mocker, collection)

        # Assert: the merge still lands (aliases) but writes no `sources` and no
        # synthetic `merge:` id anywhere.
        winner_writes = [
            call
            for call in collection.update_one.call_args_list
            if call.args[0]["_id"] == _WINNER_ID
        ]
        assert len(winner_writes) == 1
        set_stage = winner_writes[0].args[1][0]["$set"]
        assert "aliases" in set_stage
        assert "sources" not in set_stage
        assert "merge:" not in repr(collection.update_one.call_args_list)


# ---------------------------------------------------------------------------
# Mongo paths — real test MongoDB
# ---------------------------------------------------------------------------


@pytest.fixture
async def mongo_tenants() -> Any:
    """Fresh tenant ids on the real ``memory`` collection, cleaned up after."""

    collection = MemoryEntry.get_pymongo_collection()
    issued: list[PydanticObjectId] = []

    def _new_tenant() -> PydanticObjectId:
        issued.append(PydanticObjectId())
        return issued[-1]

    yield _new_tenant

    await collection.delete_many({"user_id": {"$in": issued}})


def _database() -> Any:
    return MemoryEntry.get_pymongo_collection().database


def _node_id(user_id: PydanticObjectId, name: str) -> str:
    return f"{user_id}:person:{name}"


async def _insert_node(
    user_id: PydanticObjectId,
    name: str,
    *,
    node_type: NodeType = NodeType.PERSON,
    created_at: datetime = _NOW,
    confidence: float = 0.8,
    sources: list[ObjectId] | None = None,
    node_id: str | None = None,
) -> str:
    row_id = node_id or _node_id(user_id, name)
    await _database()[MEMORY_COLLECTION].insert_one(
        {
            "_id": row_id,
            "user_id": user_id,
            "kind": "node",
            "type": node_type.value,
            "name": name,
            "aliases": [],
            "properties": {},
            "sources": sources or [],
            "confidence": confidence,
            "created_at": created_at,
            "updated_at": created_at,
        }
    )
    return row_id


async def _insert_edge(
    user_id: PydanticObjectId,
    source_id: str,
    edge_type: EdgeType,
    target_id: str,
    *,
    properties: dict[str, Any] | None = None,
    sources: list[ObjectId] | None = None,
) -> str:
    edge_id = build_edge_id(source_id, edge_type, target_id)
    await _database()[MEMORY_COLLECTION].insert_one(
        {
            "_id": edge_id,
            "user_id": user_id,
            "kind": "edge",
            "type": edge_type.value,
            "source_node_id": source_id,
            "source_type": "person",
            "target_node_id": target_id,
            "target_type": "person",
            "properties": properties or {},
            "sources": sources or [],
            "created_at": _NOW,
            "updated_at": _NOW,
        }
    )
    return edge_id


async def _insert_same_as(
    user_id: PydanticObjectId,
    source_id: str,
    target_id: str,
    *,
    confidence: float = 0.9,
    status: str = "pending",
    match_type: str = "embedding",
) -> str:
    return await _insert_edge(
        user_id,
        source_id,
        EdgeType.SAME_AS,
        target_id,
        properties={
            "status": status,
            "confidence": confidence,
            "match_type": match_type,
            "created_at": _NOW,
        },
    )


async def _row(row_id: str) -> dict[str, Any] | None:
    return await _database()[MEMORY_COLLECTION].find_one({"_id": row_id})


class TestFindPendingDuplicatesOnMongo:
    async def test_lists_pending_pairs_hydrated_and_sorted_by_score(
        self, mongo_tenants
    ) -> None:
        user = mongo_tenants()
        alice, alyce, bob, bobby = [
            await _insert_node(user, name)
            for name in ("alice", "alyce", "bob", "bobby")
        ]
        low = await _insert_same_as(
            user, bob, bobby, confidence=0.7, match_type="fuzzy"
        )
        high = await _insert_same_as(user, alice, alyce, confidence=0.95)

        pairs = await find_pending_duplicates(_database(), user_id=user)

        assert [p.edge_id for p in pairs] == [high, low]
        assert pairs[0] == PendingDuplicate(
            source_node_id=alice,
            target_node_id=alyce,
            source_name="alice",
            target_name="alyce",
            entity_type=NodeType.PERSON,
            similarity_score=0.95,
            match_type="embedding",
            flagged_at=pairs[0].flagged_at,
            edge_id=high,
        )
        assert pairs[1].match_type == "fuzzy"

    async def test_only_pending_pairs_of_the_tenant_are_listed(
        self, mongo_tenants
    ) -> None:
        user, other = mongo_tenants(), mongo_tenants()
        a, b, c = [await _insert_node(user, name) for name in ("a", "b", "c")]
        x, y = [await _insert_node(other, name) for name in ("x", "y")]
        pending = await _insert_same_as(user, a, b)
        await _insert_same_as(user, a, c, status="rejected")
        await _insert_same_as(other, x, y)

        pairs = await find_pending_duplicates(_database(), user_id=user)

        assert [p.edge_id for p in pairs] == [pending]

    @pytest.mark.parametrize("foreign_end", ["source", "target"])
    async def test_a_pair_whose_endpoint_belongs_to_another_tenant_is_hidden(
        self, mongo_tenants, foreign_end: str
    ) -> None:
        user, other = mongo_tenants(), mongo_tenants()
        mine = await _insert_node(user, "mine")
        theirs = await _insert_node(other, "theirs")
        source, target = (theirs, mine) if foreign_end == "source" else (mine, theirs)
        await _insert_same_as(user, source, target)

        pairs = await find_pending_duplicates(_database(), user_id=user)

        assert pairs == []

    async def test_entity_type_filter_keeps_only_that_source_type(
        self, mongo_tenants
    ) -> None:
        user = mongo_tenants()
        ann, anne = [await _insert_node(user, name) for name in ("ann", "anne")]
        acme, acme_inc = [
            await _insert_node(
                user,
                name,
                node_type=NodeType.ORGANIZATION,
                node_id=f"{user}:organization:{name}",
            )
            for name in ("acme", "acme-inc")
        ]
        await _insert_same_as(user, ann, anne)
        organisations = await _insert_same_as(user, acme, acme_inc)

        pairs = await find_pending_duplicates(
            _database(), user_id=user, entity_type=NodeType.ORGANIZATION
        )

        assert [p.edge_id for p in pairs] == [organisations]

    async def test_limit_keeps_the_highest_scores(self, mongo_tenants) -> None:
        user = mongo_tenants()
        nodes = [await _insert_node(user, f"n{i}") for i in range(6)]
        scores = [0.6, 0.9, 0.8]
        edges = [
            await _insert_same_as(user, nodes[2 * i], nodes[2 * i + 1], confidence=s)
            for i, s in enumerate(scores)
        ]

        pairs = await find_pending_duplicates(_database(), user_id=user, limit=2)

        assert [p.edge_id for p in pairs] == [edges[1], edges[2]]


class TestGetSameAsClusterOnMongo:
    async def test_returns_the_seed_and_its_single_hop_same_as_neighbours(
        self, mongo_tenants
    ) -> None:
        user = mongo_tenants()
        seed, left, right, far, friend = [
            await _insert_node(user, name)
            for name in ("seed", "left", "right", "far", "friend")
        ]
        await _insert_same_as(user, seed, right)
        await _insert_same_as(user, left, seed, status="rejected")
        await _insert_same_as(user, right, far)
        await _insert_edge(user, seed, EdgeType.RELATED_TO, friend)

        cluster = await get_same_as_cluster(_database(), seed, user_id=user)

        assert cluster == {seed, left, right}

    async def test_another_tenant_sees_only_the_seed(self, mongo_tenants) -> None:
        user, other = mongo_tenants(), mongo_tenants()
        seed, twin = [await _insert_node(user, name) for name in ("seed", "twin")]
        await _insert_same_as(user, seed, twin)

        cluster = await get_same_as_cluster(_database(), seed, user_id=other)

        assert cluster == {seed}


class TestReviewDuplicateOnMongo:
    async def _pair(self, user: PydanticObjectId) -> tuple[str, str, str]:
        winner = await _insert_node(
            user, "alice", created_at=_NOW - timedelta(days=1), sources=[ObjectId()]
        )
        loser = await _insert_node(user, "alyce", sources=[ObjectId()])
        same_as = await _insert_same_as(user, loser, winner)
        return winner, loser, same_as

    async def test_reject_marks_the_edge_and_leaves_the_nodes(
        self, mongo_tenants
    ) -> None:
        user = mongo_tenants()
        winner, loser, same_as = await self._pair(user)

        result = await review_duplicate(
            _database(),
            user_id=user,
            source_node_id=winner,
            target_node_id=loser,
            decision=ReviewDecision.REJECT,
            reviewed_by="tester",
        )

        edge = await _row(same_as)
        assert (result.decision, result.winner_node_id, result.same_as_edge_id) == (
            ReviewDecision.REJECT,
            None,
            same_as,
        )
        assert edge["properties"]["status"] == "rejected"
        assert edge["properties"]["reviewed_by"] == "tester"
        assert "merged_into" not in await _row(loser)

    async def test_confirm_merges_the_loser_into_the_older_winner(
        self, mongo_tenants
    ) -> None:
        user = mongo_tenants()
        winner, loser, same_as = await self._pair(user)
        friend = await _insert_node(user, "friend")
        await _insert_edge(user, loser, EdgeType.RELATED_TO, friend)

        result = await review_duplicate(
            _database(),
            user_id=user,
            source_node_id=loser,
            target_node_id=winner,
            decision=ReviewDecision.CONFIRM,
            reviewed_by="tester",
        )

        assert (result.winner_node_id, result.loser_node_id) == (winner, loser)
        assert result.edges_transferred == 1
        assert (await _row(loser))["merged_into"] == winner
        assert "alyce" in (await _row(winner))["aliases"]
        assert await _row(build_edge_id(loser, EdgeType.RELATED_TO, friend)) is None
        assert await _row(build_edge_id(winner, EdgeType.RELATED_TO, friend))
        edge = await _row(same_as)
        assert edge["properties"]["status"] == "confirmed"
        assert edge["properties"]["winner_node_id"] == winner

    async def test_a_second_confirm_returns_the_first_result_without_remerging(
        self, mongo_tenants
    ) -> None:
        user = mongo_tenants()
        winner, loser, _ = await self._pair(user)
        kwargs = {
            "user_id": user,
            "source_node_id": winner,
            "target_node_id": loser,
            "decision": ReviewDecision.CONFIRM,
            "reviewed_by": "tester",
        }
        first = await review_duplicate(_database(), **kwargs)
        winner_after_first = await _row(winner)

        second = await review_duplicate(_database(), **kwargs)

        assert second == first
        assert await _row(winner) == winner_after_first

    async def test_a_second_reject_is_a_no_op(self, mongo_tenants) -> None:
        user = mongo_tenants()
        winner, loser, same_as = await self._pair(user)
        kwargs = {
            "user_id": user,
            "source_node_id": winner,
            "target_node_id": loser,
            "decision": ReviewDecision.REJECT,
            "reviewed_by": "tester",
        }
        await review_duplicate(_database(), **kwargs)

        second = await review_duplicate(_database(), **kwargs)

        assert second.decision is ReviewDecision.REJECT
        assert (await _row(same_as))["properties"]["status"] == "rejected"

    @pytest.mark.parametrize(
        ("first", "then"),
        [
            (ReviewDecision.CONFIRM, ReviewDecision.REJECT),
            (ReviewDecision.REJECT, ReviewDecision.CONFIRM),
        ],
        ids=["reject-after-confirm", "confirm-after-reject"],
    )
    async def test_a_cross_decision_transition_is_refused(
        self, mongo_tenants, first: ReviewDecision, then: ReviewDecision
    ) -> None:
        user = mongo_tenants()
        winner, loser, _ = await self._pair(user)
        kwargs = {
            "user_id": user,
            "source_node_id": winner,
            "target_node_id": loser,
            "reviewed_by": "tester",
        }
        await review_duplicate(_database(), decision=first, **kwargs)

        with pytest.raises(ValueError, match="already in terminal state"):
            await review_duplicate(_database(), decision=then, **kwargs)

    async def test_another_tenants_pair_is_refused(self, mongo_tenants) -> None:
        user, other = mongo_tenants(), mongo_tenants()
        winner, loser, _ = await self._pair(user)

        with pytest.raises(ValueError, match="no SAME_AS edge"):
            await review_duplicate(
                _database(),
                user_id=other,
                source_node_id=winner,
                target_node_id=loser,
                decision=ReviewDecision.REJECT,
                reviewed_by="tester",
            )
