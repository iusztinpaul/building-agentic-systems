import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import State, StateType
from prefect.exceptions import ObjectNotFound
from prefect.settings import PREFECT_API_URL, PREFECT_UI_URL, temporary_settings

from tree.flow_runs import PartialIngestError
from tree.memory.pipeline import ClusteringStats
from tree.offline import (
    dispatch_offline_pipeline,
    offline_pipeline,
    trigger_url_batch_ingest,
)
from tree.orchestrator import deployment_full_names

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_OTHER_USER_ID = PydanticObjectId("507f1f77bcf86cd799439012")
_DOC_ID = "68a1f1f77bcf86cd799439ab"
_OTHER_DOC_ID = "68a1f1f77bcf86cd799439ac"
_SOURCE_URI = "https://www.youtube.com/watch?v=abc"
_OTHER_SOURCE_URI = "file:///tmp/a.md"
_EMBEDDED = 7
_CLUSTERING_STATS = ClusteringStats(
    run_id="run-1", chunks_total=40, clustered=35, noise=5, clusters=2
)
_EMPTY_RESULT = {"data": None, "extraction": {}, "indexing": {}, "clustering": {}}


@dataclass
class _FakeStats:
    """Both coordinators' fan-out stats (the item fields are the data one's)."""

    shards_total: int = 1
    succeeded: int = 1
    failed: int = 0
    failures: dict[str, str] = field(default_factory=dict)
    items_failed: int = 0
    item_failures: dict[str, str] = field(default_factory=dict)


@pytest.fixture
def phases(mocker) -> MagicMock:
    """Every phase body and the user lookup, stubbed under one call recorder."""

    recorder = MagicMock()
    for name, target, result in (
        ("data", "data_etl_coordinator", _FakeStats()),
        ("extraction", "memory_extract_etl_coordinator", _FakeStats()),
        ("indexing", "memory_indexing", _EMBEDDED),
        ("clustering", "memory_clustering", _CLUSTERING_STATS),
        ("users", "resolve_target_user_ids", [_USER_ID]),
    ):
        stub = mocker.patch(
            f"tree.offline.{target}", new_callable=AsyncMock, return_value=result
        )
        recorder.attach_mock(stub, name)
    return recorder


@pytest.fixture
def find_documents(mocker) -> MagicMock:
    """Two stored documents, returned in the opposite order to the tests' URIs."""

    documents = [
        SimpleNamespace(id=_OTHER_DOC_ID, source_uri=_OTHER_SOURCE_URI),
        SimpleNamespace(id=_DOC_ID, source_uri=_SOURCE_URI),
    ]
    mocker.patch("tree.offline.init_mongodb", new_callable=AsyncMock)
    return mocker.patch(
        "tree.offline.Document.find",
        return_value=MagicMock(to_list=AsyncMock(return_value=documents)),
    )


@pytest.fixture
def run_deployment(mocker) -> AsyncMock:
    return mocker.patch(
        "tree.offline.run_deployment",
        new_callable=AsyncMock,
        return_value=SimpleNamespace(id="run-1", state=State(type=StateType.PENDING)),
    )


def _called(phases: MagicMock) -> list[str]:
    return [name for name, _, _ in phases.mock_calls]


class TestPhases:
    async def test_each_phase_covers_every_user_before_the_next_one_starts(
        self, phases: MagicMock
    ) -> None:
        phases.users.return_value = [_USER_ID, _OTHER_USER_ID]

        result = await offline_pipeline(user_id=None, run_clustering=True)

        per_user = [
            (name, args[0] if args else kwargs["user_id"])
            for name, args, kwargs in phases.mock_calls
            if name not in ("data", "users")
        ]
        assert _called(phases)[0] == "data"
        assert per_user == [
            (phase, user)
            for phase in ("extraction", "indexing", "clustering")
            for user in (_USER_ID, _OTHER_USER_ID)
        ]
        users = {str(_USER_ID), str(_OTHER_USER_ID)}
        assert set(result["extraction"]) == set(result["indexing"]) == users
        assert result["indexing"][str(_USER_ID)] == {"embedded": _EMBEDDED}
        assert result["clustering"] == {
            user: _CLUSTERING_STATS.model_dump() for user in users
        }
        json.dumps(result)

    async def test_the_source_selectors_reach_the_data_phase_untouched(
        self, phases: MagicMock
    ) -> None:
        sources = [{"type": "web", "uri": "https://example.com"}]

        await offline_pipeline(
            user_id=_USER_ID, source_files=["sources/listen.yaml"], sources=sources
        )

        phases.data.assert_awaited_once_with(
            user_id=_USER_ID, source_files=["sources/listen.yaml"], sources=sources
        )

    async def test_clustering_runs_only_on_request(self, phases: MagicMock) -> None:
        result = await offline_pipeline(user_id=_USER_ID)

        assert _called(phases) == ["data", "users", "extraction", "indexing"]
        assert result["clustering"] == {}

    @pytest.mark.parametrize(
        ("only", "called"),
        [
            ("run_data", ["data"]),
            ("run_extraction", ["users", "extraction"]),
            ("run_indexing", ["users", "indexing"]),
            ("run_clustering", ["users", "clustering"]),
            (None, []),
        ],
    )
    async def test_a_disabled_phase_does_no_work(
        self, phases: MagicMock, only: str | None, called: list[str]
    ) -> None:
        flags = ("run_data", "run_extraction", "run_indexing", "run_clustering")

        result = await offline_pipeline(
            user_id=_USER_ID, **{flag: flag == only for flag in flags}
        )

        assert _called(phases) == called
        skipped = result.keys() - set(called)
        assert {phase: result[phase] for phase in skipped} == {
            phase: _EMPTY_RESULT[phase] for phase in skipped
        }


class TestDocumentSelectors:
    async def test_document_ids_narrow_the_extraction(self, phases: MagicMock) -> None:
        await offline_pipeline(user_id=_USER_ID, document_ids=[_DOC_ID])

        phases.extraction.assert_awaited_once_with(_USER_ID, document_ids=[_DOC_ID])

    async def test_source_uris_resolve_to_this_users_ids_in_caller_order(
        self, phases: MagicMock, find_documents: MagicMock
    ) -> None:
        """A pasted link still carries the tracking params the stored key dropped."""

        await offline_pipeline(
            user_id=_USER_ID,
            source_uris=[f"{_SOURCE_URI}&utm_source=x", _OTHER_SOURCE_URI],
        )

        find_documents.assert_called_once_with(
            {
                "user_id": _USER_ID,
                "source_uri": {"$in": [_SOURCE_URI, _OTHER_SOURCE_URI]},
            }
        )
        phases.extraction.assert_awaited_once_with(
            _USER_ID, document_ids=[_DOC_ID, _OTHER_DOC_ID]
        )

    async def test_both_selectors_are_merged_without_repeats(
        self, phases: MagicMock, find_documents: MagicMock
    ) -> None:
        await offline_pipeline(
            user_id=_USER_ID,
            document_ids=[_OTHER_DOC_ID],
            source_uris=[_SOURCE_URI, _OTHER_SOURCE_URI],
        )

        phases.extraction.assert_awaited_once_with(
            _USER_ID, document_ids=[_OTHER_DOC_ID, _DOC_ID]
        )

    async def test_an_unknown_uri_fails_before_any_phase(
        self, phases: MagicMock, find_documents: MagicMock
    ) -> None:
        unknown = "https://example.com/typo"

        with pytest.raises(ValueError, match=re.escape(unknown)):
            await offline_pipeline(user_id=_USER_ID, source_uris=[_SOURCE_URI, unknown])

        assert _called(phases) == []

    @pytest.mark.parametrize(
        "selector", [{"document_ids": [_DOC_ID]}, {"source_uris": [_SOURCE_URI]}]
    )
    @pytest.mark.parametrize("edge", [offline_pipeline, dispatch_offline_pipeline])
    async def test_a_selector_without_a_user_is_refused_at_both_edges(
        self,
        phases: MagicMock,
        find_documents: MagicMock,
        run_deployment: AsyncMock,
        edge: Callable[..., Awaitable[dict[str, Any]]],
        selector: dict[str, list[str]],
    ) -> None:
        """Fanned over every user, it would reach another tenant's documents."""

        (name,) = selector

        with pytest.raises(ValueError, match=f"{name} is single-tenant"):
            await edge(user_id=None, **selector)

        assert _called(phases) == []
        find_documents.assert_not_called()
        run_deployment.assert_not_awaited()


class TestPartialIngestFailsTheRun:
    """A failure is isolated so every phase still runs, then it fails the run."""

    @pytest.mark.parametrize("phase", ["extraction", "indexing", "clustering"])
    async def test_one_users_failure_does_not_stop_the_other_user(
        self, phases: MagicMock, phase: str
    ) -> None:
        stub = getattr(phases, phase)
        phases.users.return_value = [_USER_ID, _OTHER_USER_ID]
        stub.side_effect = [RuntimeError("boom"), stub.return_value]

        with pytest.raises(PartialIngestError) as error:
            await offline_pipeline(user_id=None, run_clustering=True)

        assert phases.extraction.await_count == 2
        assert phases.indexing.await_count == 2
        assert phases.clustering.await_count == 2
        assert f"{phase} user={_USER_ID} failed (boom)" in str(error.value)
        assert str(_OTHER_USER_ID) not in str(error.value)

    @pytest.mark.parametrize(
        ("phase", "stats", "message"),
        [
            pytest.param(
                "extraction",
                _FakeStats(succeeded=0, failed=1, failures={"0": "AutoReconnect"}),
                f"extraction user={_USER_ID} 1/1 shards failed "
                "(shard=0: AutoReconnect)",
                id="extraction-shard",
            ),
            pytest.param(
                "data",
                _FakeStats(
                    shards_total=2, failed=1, failures={f"{_USER_ID}:1": "Crashed"}
                ),
                f"data 1/2 shards failed (user={_USER_ID} shard=1: Crashed)",
                id="data-shard",
            ),
            pytest.param(
                "data",
                _FakeStats(items_failed=3, item_failures={f"{_USER_ID}:2": "dns"}),
                f"data 3 items failed (user={_USER_ID} shard=2: dns)",
                id="items-in-a-healthy-data-shard",
            ),
        ],
    )
    async def test_a_partial_fan_out_fails_the_run_after_indexing(
        self, phases: MagicMock, phase: str, stats: _FakeStats, message: str
    ) -> None:
        getattr(phases, phase).return_value = stats

        with pytest.raises(PartialIngestError) as error:
            await offline_pipeline(user_id=_USER_ID)

        phases.indexing.assert_awaited_once()
        assert str(error.value).endswith(f": {message}")

    async def test_the_message_names_every_failing_phase(
        self, phases: MagicMock
    ) -> None:
        phases.data.return_value = _FakeStats(
            items_failed=1, item_failures={f"{_USER_ID}:0": "dns"}
        )
        for stub in (phases.extraction, phases.indexing, phases.clustering):
            stub.side_effect = RuntimeError("boom")

        with pytest.raises(PartialIngestError) as error:
            await offline_pipeline(user_id=_USER_ID, run_clustering=True)

        named = re.findall(
            r"(data|extraction|indexing|clustering) (?:\d|user=)", str(error.value)
        )
        assert named == ["data", "extraction", "indexing", "clustering"]

    async def test_a_run_with_nothing_to_do_completes(self, phases: MagicMock) -> None:
        phases.data.return_value = _FakeStats(shards_total=0, succeeded=0)
        phases.extraction.return_value = _FakeStats(shards_total=0, succeeded=0)

        result = await offline_pipeline(user_id=_USER_ID)

        assert result["extraction"][str(_USER_ID)]["shards_total"] == 0

    @pytest.mark.parametrize(
        ("up_to_date", "level"), [(False, logging.WARNING), (True, logging.INFO)]
    )
    async def test_a_clustering_skip_is_reported_without_failing_the_run(
        self,
        phases: MagicMock,
        caplog: pytest.LogCaptureFixture,
        up_to_date: bool,
        level: int,
    ) -> None:
        """Only a skip the operator can act on is worth a warning."""

        phases.clustering.return_value = ClusteringStats(
            run_id="run-2", skipped_reason="the skip reason", up_to_date=up_to_date
        )

        with caplog.at_level(logging.INFO):
            await offline_pipeline(user_id=_USER_ID, run_clustering=True)

        levels = [
            record.levelno
            for record in caplog.records
            if "the skip reason" in record.getMessage()
        ]
        assert levels == [level]


class TestDispatchOfflinePipeline:
    async def test_submits_the_default_run_without_waiting_for_it(
        self, run_deployment: AsyncMock
    ) -> None:
        result = await dispatch_offline_pipeline(user_id=_USER_ID)

        assert result == {"status": "pending", "flow_run_id": "run-1"}
        run_deployment.assert_awaited_once()
        assert run_deployment.await_args.args[0] in deployment_full_names()
        assert run_deployment.await_args.kwargs == {
            "timeout": 0,
            "parameters": {
                "user_id": str(_USER_ID),
                "source_files": None,
                "sources": None,
                "run_data": True,
                "run_extraction": True,
                "run_indexing": True,
                "run_clustering": False,
                "document_ids": None,
                "source_uris": None,
            },
        }

    async def test_every_selector_and_phase_flag_survives_the_trip(
        self, run_deployment: AsyncMock
    ) -> None:
        """A dropped one would complete green after running something else."""

        selection = {
            "source_files": ["sources/listen.yaml"],
            "sources": [{"type": "web", "uri": "https://example.com"}],
            "run_data": False,
            "run_extraction": False,
            "run_indexing": False,
            "run_clustering": True,
            "document_ids": [_DOC_ID],
            "source_uris": [_SOURCE_URI],
        }

        await dispatch_offline_pipeline(user_id=_USER_ID, **selection)

        parameters = run_deployment.await_args.kwargs["parameters"]
        assert parameters == {"user_id": str(_USER_ID), **selection}

    async def test_a_submission_failure_reaches_the_caller(
        self, run_deployment: AsyncMock
    ) -> None:
        run_deployment.side_effect = RuntimeError("Failed to reach API")

        with pytest.raises(RuntimeError, match="Failed to reach API"):
            await dispatch_offline_pipeline(user_id=_USER_ID)


class TestTriggerUrlBatchIngest:
    async def test_submits_the_urls_with_the_data_phase_only(
        self, run_deployment: AsyncMock
    ) -> None:
        """Extraction would cover every pending document, not just these URLs."""

        await trigger_url_batch_ingest(
            ["https://a.example/post?x=1", "https://youtu.be/abc"], _USER_ID
        )

        run_deployment.assert_awaited_once()
        parameters = run_deployment.await_args.kwargs["parameters"]
        assert parameters["user_id"] == str(_USER_ID)
        assert [(s["uri"], s["type"]) for s in parameters["sources"]] == [
            ("https://a.example/post?x=1", "web"),
            ("https://youtu.be/abc", "youtube_video"),
        ]
        assert {flag for flag, value in parameters.items() if value is True} == {
            "run_data"
        }

    async def test_returns_the_run_id_and_its_ui_link(
        self, run_deployment: AsyncMock
    ) -> None:
        run_id = "0d9c3c1e-6d0f-4c39-9d7f-0b6c1f2a3b4c"
        run_deployment.return_value.id = run_id

        with temporary_settings(
            {
                PREFECT_API_URL: "http://127.0.0.1:4200/api",
                PREFECT_UI_URL: "http://127.0.0.1:4200",
            }
        ):
            result = await trigger_url_batch_ingest(["https://a.example"], _USER_ID)

        assert result == {
            "flow_run_id": run_id,
            "tracking_url": f"http://127.0.0.1:4200/runs/flow-run/{run_id}",
        }

    async def test_no_urls_raise_before_any_submission(
        self, run_deployment: AsyncMock
    ) -> None:
        with pytest.raises(ValueError, match="urls must not be empty"):
            await trigger_url_batch_ingest([], _USER_ID)

        run_deployment.assert_not_awaited()

    async def test_an_unregistered_deployment_says_how_to_register_it(
        self, run_deployment: AsyncMock
    ) -> None:
        run_deployment.side_effect = ObjectNotFound(http_exc=None)

        with pytest.raises(RuntimeError, match="make memory-serve-workflows"):
            await trigger_url_batch_ingest(["https://a.example"], _USER_ID)
