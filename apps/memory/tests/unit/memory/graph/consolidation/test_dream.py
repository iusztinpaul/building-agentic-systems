from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tree.entities.memory import EdgeType, MemoryEntry, NodeType, to_stored_vector
from tree.memory.graph.consolidation import dream as dream_mod
from tree.memory.graph.consolidation.dream import (
    DreamPair,
    DreamStats,
    _collect_dream_candidates,
    _partition_node_types,
)
from tree.memory.graph.dedup import (
    DeduplicationConfig,
    DeduplicationResult,
    decide_from_candidates,
)

_LAST_RUN = datetime(2026, 5, 10, 0, 0, tzinfo=UTC)
_FRESH = _LAST_RUN + timedelta(days=1)
_OLD = _LAST_RUN - timedelta(days=7)
_CONFIG = DeduplicationConfig(use_fuzzy_matching=False)


def _atlas(cosine: float) -> float:
    """The score ``$vectorSearch`` reports for a raw cosine."""

    return (1.0 + cosine) / 2.0


async def _insert_node(
    user_id: PydanticObjectId, name: str, *, updated_at: datetime, **fields: Any
) -> str:
    row = {
        "_id": f"{user_id}:person:{name}",
        "user_id": user_id,
        "kind": "node",
        "type": NodeType.PERSON.value,
        "name": name,
        "embedding": to_stored_vector([1.0, 0.0]),
        "merged_into": None,
        "updated_at": updated_at,
        "created_at": updated_at,
        **fields,
    }
    await MemoryEntry.get_pymongo_collection().insert_one(row)
    return row["_id"]


def _patch_search(
    mocker: MockerFixture, hits: dict[str, dict[str, float]]
) -> MagicMock:
    """Vector search finds the driving node itself plus ``hits[node]`` by cosine."""

    def _dedupe(**kwargs: Any) -> DeduplicationResult:
        found = {kwargs["incoming_node_id"]: 1.0} | hits.get(
            kwargs["incoming_node_id"], {}
        )
        return decide_from_candidates(
            name=kwargs["name"],
            candidates=[
                {"_id": node_id, "name": node_id, "similarity_score": _atlas(cosine)}
                for node_id, cosine in found.items()
            ],
            config=kwargs["config"],
        )

    return mocker.patch.object(dream_mod, "dedupe_entity", side_effect=_dedupe)


async def _sweep(
    user_id: PydanticObjectId, max_pairs: int = 100
) -> tuple[list[DreamPair], DreamStats]:
    return await _collect_dream_candidates(
        database=MemoryEntry.get_pymongo_collection().database,
        user_id=user_id,
        last_run_at=_LAST_RUN,
        dedup_config=_CONFIG,
        max_pairs=max_pairs,
    )


@given(
    cosines=st.dictionaries(st.sampled_from("abcdef"), st.floats(-1.0, 1.0)),
    excluded=st.sets(st.sampled_from("abcdef")),
)
def test_the_tier_follows_the_best_candidate_left(
    cosines: dict[str, float], excluded: set[str]
) -> None:
    result = decide_from_candidates(
        name="x",
        candidates=[
            {"_id": key, "name": key, "similarity_score": _atlas(cosine)}
            for key, cosine in cosines.items()
        ],
        config=_CONFIG,
        exclude_ids=excluded,
    )

    eligible = {key: value for key, value in cosines.items() if key not in excluded}
    if result.action == "none":
        assert all(value < _CONFIG.flag_threshold + 1e-9 for value in eligible.values())
        return
    assert result.matched_node_id in eligible
    assert result.similarity_score == pytest.approx(max(eligible.values()))
    assert (result.action == "merged") == (
        result.similarity_score >= _CONFIG.auto_merge_threshold
    )


def test_structural_nodes_are_never_swept() -> None:
    swept = set(_partition_node_types())

    assert NodeType.PERSON in swept
    assert swept.isdisjoint({NodeType.DOCUMENT, NodeType.CHUNK})


async def test_only_live_embedded_nodes_touched_since_the_last_run_drive(
    mocker: MockerFixture,
) -> None:
    user_id = PydanticObjectId()
    fresh = await _insert_node(user_id, "fresh", updated_at=_FRESH)
    await _insert_node(user_id, "old", updated_at=_OLD)
    await _insert_node(user_id, "pending", updated_at=_FRESH, embedding=None)
    await _insert_node(user_id, "merged", updated_at=_FRESH, merged_into=fresh)
    await _insert_node(PydanticObjectId(), "stranger", updated_at=_FRESH)
    search = _patch_search(mocker, {})

    pairs, stats = await _sweep(user_id)

    assert [call.kwargs["incoming_node_id"] for call in search.call_args_list] == [
        fresh
    ]
    assert search.call_args.kwargs["embedding"] == [1.0, 0.0]
    assert (pairs, stats.nodes_driven) == ([], 1)


@pytest.mark.parametrize(
    ("cosine", "action"), [(0.97, "merged"), (0.88, "flagged"), (0.2, None)]
)
async def test_a_fresh_node_is_paired_with_an_older_twin(
    mocker: MockerFixture, cosine: float, action: str | None
) -> None:
    """The twin predates the last run, so the search space ignores the watermark."""

    user_id = PydanticObjectId()
    fresh = await _insert_node(user_id, "fresh", updated_at=_FRESH)
    twin = await _insert_node(user_id, "a-twin", updated_at=_OLD)
    _patch_search(mocker, {fresh: {twin: cosine}})

    pairs, stats = await _sweep(user_id)

    assert [pair.action for pair in pairs] == ([action] if action else [])
    assert (stats.auto_merged, stats.flagged) == (
        int(action == "merged"),
        int(action == "flagged"),
    )
    for pair in pairs:
        assert (pair.driving_id, pair.matched_id) == (fresh, twin)
        assert (pair.id1, pair.id2) == (twin, fresh)
        assert pair.similarity_score == pytest.approx(cosine)


async def test_two_fresh_twins_make_one_pair(mocker: MockerFixture) -> None:
    user_id = PydanticObjectId()
    first = await _insert_node(user_id, "a", updated_at=_FRESH)
    second = await _insert_node(user_id, "b", updated_at=_FRESH)
    _patch_search(mocker, {first: {second: 0.97}, second: {first: 0.97}})

    pairs, stats = await _sweep(user_id)

    assert [(pair.id1, pair.id2) for pair in pairs] == [(first, second)]
    assert (stats.nodes_driven, stats.auto_merged) == (2, 1)


@pytest.mark.parametrize("status", ["pending", "confirmed", "rejected"])
@pytest.mark.parametrize("fresh_is_source", [True, False])
async def test_a_pair_that_was_already_decided_is_skipped(
    mocker: MockerFixture, status: str, fresh_is_source: bool
) -> None:
    user_id = PydanticObjectId()
    fresh = await _insert_node(user_id, "fresh", updated_at=_FRESH)
    twin = await _insert_node(user_id, "twin", updated_at=_OLD)
    source, target = (fresh, twin) if fresh_is_source else (twin, fresh)
    await MemoryEntry.get_pymongo_collection().insert_one(
        {
            "_id": f"{source}|same_as|{target}",
            "user_id": user_id,
            "kind": "edge",
            "type": EdgeType.SAME_AS.value,
            "source_node_id": source,
            "target_node_id": target,
            "properties": {"status": status},
        }
    )
    _patch_search(mocker, {fresh: {twin: 0.97}})

    pairs, stats = await _sweep(user_id)

    assert (pairs, stats.skipped_existing_same_as) == ([], 1)


async def test_the_sweep_stops_at_the_pair_cap(mocker: MockerFixture) -> None:
    user_id = PydanticObjectId()
    hits = {}
    for name in ("a", "b"):
        node_id = await _insert_node(user_id, name, updated_at=_FRESH)
        hits[node_id] = {f"{node_id}-twin": 0.97}
    _patch_search(mocker, hits)

    pairs, stats = await _sweep(user_id, max_pairs=1)

    assert (len(pairs), stats.cap_hit) == (1, True)


class TestSupersessionSweep:
    @pytest.fixture
    def calls(self, mocker: MockerFixture) -> MagicMock:
        """Records model construction, warm-up and the resolver in call order."""

        calls = MagicMock()
        calls.get_llm.return_value = "llm"
        calls.get_search_embedding_model.return_value = "embedder"
        calls.prewarm_models = AsyncMock()
        calls.resolve_supersessions = AsyncMock(return_value=[])
        for name in (
            "get_llm",
            "get_search_embedding_model",
            "prewarm_models",
            "resolve_supersessions",
        ):
            mocker.patch.object(dream_mod, name, getattr(calls, name))
        return calls

    async def _run(self, user_id: PydanticObjectId, *, dry_run: bool) -> None:
        await dream_mod._supersession_sweep(
            database=MemoryEntry.get_pymongo_collection().database,
            user_id=user_id,
            last_run_at=_LAST_RUN,
            dry_run=dry_run,
        )

    @pytest.mark.parametrize(("updated_at", "dry_run"), [(_FRESH, True), (_OLD, False)])
    async def test_no_model_is_built_when_there_is_nothing_to_judge(
        self, calls: MagicMock, updated_at: datetime, dry_run: bool
    ) -> None:
        user_id = PydanticObjectId()
        await _insert_node(
            user_id, "tea", updated_at=updated_at, type=NodeType.PREFERENCE.value
        )

        await self._run(user_id, dry_run=dry_run)

        assert calls.mock_calls == []

    async def test_only_current_fresh_preferences_and_facts_are_judged(
        self, calls: MagicMock
    ) -> None:
        user_id = PydanticObjectId()
        preference, fact = NodeType.PREFERENCE.value, NodeType.FACT.value
        properties = {"statement": "prefers light mode", "category": "ui"}
        await _insert_node(
            user_id,
            "light",
            updated_at=_FRESH,
            type=preference,
            subtype="explicit",
            properties=properties,
            embedding=None,
        )
        await _insert_node(user_id, "lives-in", updated_at=_FRESH, type=fact)
        await _insert_node(user_id, "stale", updated_at=_OLD, type=preference)
        await _insert_node(user_id, "paul", updated_at=_FRESH)
        await _insert_node(
            user_id, "ended", updated_at=_FRESH, type=preference, valid_until=_FRESH
        )

        await self._run(user_id, dry_run=False)

        order = [name for name, _, _ in calls.mock_calls]
        assert order.index("prewarm_models") < order.index("resolve_supersessions")
        calls.prewarm_models.assert_awaited_once_with("llm", "embedder")
        kwargs = calls.resolve_supersessions.await_args.kwargs
        assert (kwargs["llm"], kwargs["embedding_model"]) == ("llm", "embedder")
        judged = [node for raw in kwargs["raws"] for node in raw.extracted.nodes]
        assert [node.name for node in judged] == ["light", "lives-in"]
        assert (judged[0].type, judged[0].subtype, judged[0].properties) == (
            NodeType.PREFERENCE,
            "explicit",
            properties,
        )


class TestAllUsersFlow:
    @pytest.fixture(autouse=True)
    def _no_opik(self, mocker: MockerFixture) -> None:
        mocker.patch.object(dream_mod, "configure_opik")
        mocker.patch.object(dream_mod, "flush_opik")
        mocker.patch.object(dream_mod, "span", return_value=nullcontext())
        mocker.patch.object(dream_mod, "get_distributed_trace_headers", return_value={})

    @pytest.mark.parametrize(
        ("mode", "enabled", "runs"),
        [("graphrag", True, True), ("graphrag", False, False), ("rag", True, False)],
    )
    async def test_dreams_only_when_enabled_in_graphrag(
        self, mocker: MockerFixture, mode: str, enabled: bool, runs: bool
    ) -> None:
        user_id = PydanticObjectId()
        config = SimpleNamespace(
            dream=SimpleNamespace(enabled=enabled, dry_run=True),
            memory=SimpleNamespace(mode=mode),
        )
        mocker.patch.object(dream_mod, "_live_app_config", return_value=config)
        connect = mocker.patch.object(
            dream_mod, "init_mongodb", AsyncMock(return_value=MagicMock())
        )
        mocker.patch.object(
            dream_mod, "_select_active_user_ids", AsyncMock(return_value=[user_id])
        )
        dream = mocker.patch.object(dream_mod, "dream_consolidation", AsyncMock())

        stats = await dream_mod.dream_consolidation_all_users.fn()

        assert (stats.enabled, stats.succeeded) == (runs, int(runs))
        assert connect.await_count == int(runs)
        assert [
            (call.kwargs["user_id"], call.kwargs["dry_run"])
            for call in dream.await_args_list
        ] == ([(user_id, True)] if runs else [])

    async def test_one_users_failure_does_not_stop_the_others(self) -> None:
        first, failing, last = (PydanticObjectId() for _ in range(3))
        ran: list[tuple[PydanticObjectId, bool | None]] = []

        async def _runner(*, user_id: PydanticObjectId, dry_run: bool | None) -> None:
            ran.append((user_id, dry_run))
            if user_id == failing:
                raise RuntimeError("boom for this tenant")

        stats = await dream_mod._fan_out_dreams(
            user_ids=[first, failing, last], dry_run=False, runner=_runner
        )

        assert ran == [(first, False), (failing, False), (last, False)]
        assert (stats.users_total, stats.succeeded, stats.failed) == (3, 2, 1)
        assert stats.failures == {str(failing): "boom for this tenant"}
