from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import State, StateType

from tree.data.online_pipeline import FileSource, UrlSource
from tree.entities.documents import SourceType
from tree.online import (
    MAX_SOURCE_PAYLOAD_BYTES,
    IngestReceipt,
    dispatch_online_pipeline,
    online_pipeline,
    validate_online_source,
)
from tree.orchestrator import deployment_full_names

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


def _flow_run(
    run_id: str = "run-1", state_type: StateType = StateType.SCHEDULED
) -> SimpleNamespace:
    """A just-CREATED flow run, as ``run_deployment(timeout=0)`` returns it."""

    return SimpleNamespace(id=run_id, state=State(type=state_type))


class TestDataEtlOnlineFlow:
    @pytest.fixture(autouse=True)
    def _stub_infra(self, mocker) -> None:
        mocker.patch("tree.online.init_mongodb", new_callable=AsyncMock)
        mocker.patch("tree.online.flush_opik")

    @pytest.fixture
    def mock_indexing(self, mocker) -> AsyncMock:
        return mocker.patch("tree.online.memory_indexing", new_callable=AsyncMock)

    async def test_coerces_dict_source_extracts_and_indexes_inline(
        self, mocker, mock_indexing
    ) -> None:
        doc = MagicMock()
        doc.id = "68a1"
        mock_ingest = mocker.patch(
            "tree.online.online_ingest",
            new_callable=AsyncMock,
            return_value=doc,
        )
        mock_extract = mocker.patch(
            "tree.online.memory_extract_etl_worker", new_callable=AsyncMock
        )

        result = await online_pipeline(
            {"type": "url", "uri": "https://example.com"}, _USER_ID
        )

        assert result == "68a1"
        mock_ingest.assert_awaited_once_with(
            UrlSource(uri="https://example.com"), _USER_ID
        )
        mock_extract.assert_awaited_once_with(user_id=_USER_ID, document_ids=["68a1"])
        mock_indexing.assert_awaited_once_with(user_id=_USER_ID)

    async def test_duplicate_returns_none_without_extracting(
        self, mocker, mock_indexing
    ) -> None:
        mocker.patch(
            "tree.online.online_ingest",
            new_callable=AsyncMock,
            return_value=None,
        )
        mock_extract = mocker.patch(
            "tree.online.memory_extract_etl_worker", new_callable=AsyncMock
        )

        result = await online_pipeline({"type": "conversation", "text": "hi"}, _USER_ID)

        assert result is None
        mock_extract.assert_not_awaited()
        mock_indexing.assert_not_awaited()

    async def test_run_extraction_false_skips_the_memory_step(
        self, mocker, mock_indexing
    ) -> None:
        doc = MagicMock()
        mocker.patch(
            "tree.online.online_ingest",
            new_callable=AsyncMock,
            return_value=doc,
        )
        mock_extract = mocker.patch(
            "tree.online.memory_extract_etl_worker", new_callable=AsyncMock
        )
        await online_pipeline(
            FileSource(path="/tmp/x.md", content="text"),
            _USER_ID,
            run_extraction=False,
        )

        mock_extract.assert_not_awaited()
        mock_indexing.assert_not_awaited()

    async def test_failed_inline_indexing_does_not_fail_the_ingest(
        self, mocker, mock_indexing
    ) -> None:
        doc = MagicMock()
        doc.id = "68a1"
        mocker.patch(
            "tree.online.online_ingest", new_callable=AsyncMock, return_value=doc
        )
        mocker.patch("tree.online.memory_extract_etl_worker", new_callable=AsyncMock)
        mock_indexing.side_effect = RuntimeError("mongot down")

        result = await online_pipeline(
            {"type": "url", "uri": "https://example.com"}, _USER_ID
        )

        assert result == "68a1"
        mock_indexing.assert_awaited_once()


def test_a_payload_over_the_flow_run_parameter_cap_is_refused_at_the_edge() -> None:
    big = FileSource(path="/tmp/big.md", content="x" * (MAX_SOURCE_PAYLOAD_BYTES + 1))

    with pytest.raises(ValueError, match="parameter cap"):
        validate_online_source(big)


def _existing_document(
    source_type: SourceType = SourceType.WEB, doc_id: str = "507f1f77bcf86cd799439012"
) -> SimpleNamespace:
    """A Document row as the pre-flight ``find_one`` hands it back."""

    return SimpleNamespace(id=PydanticObjectId(doc_id), source_type=source_type)


class TestDispatchOnlineIngest:
    @pytest.fixture
    def mock_find_one(self, mocker) -> AsyncMock:
        """Pre-flight duplicate lookup — a MISS by default (nothing ingested yet)."""

        return mocker.patch(
            "tree.online.Document.find_one", new_callable=AsyncMock, return_value=None
        )

    @pytest.fixture(autouse=True)
    def _no_existing_document(self, mock_find_one) -> None:
        """Every test in this class needs the lookup stubbed, hit or miss."""

    async def test_submits_the_deployment_fire_and_forget(
        self, mocker, mock_find_one
    ) -> None:
        mock_run = mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            return_value=_flow_run(state_type=StateType.PENDING),
        )

        result = await dispatch_online_pipeline(
            UrlSource(uri="https://example.com"), _USER_ID
        )

        assert result == IngestReceipt(
            source_uri="https://example.com",
            duplicate=False,
            document_id=None,
            flow_run_id="run-1",
            status="pending",
        )
        mock_find_one.assert_awaited_once_with(
            {"user_id": _USER_ID, "source_uri": "https://example.com"}
        )
        mock_run.assert_awaited_once()
        assert mock_run.await_args.args[0] in deployment_full_names()
        assert mock_run.await_args.kwargs["timeout"] == 0
        assert mock_run.await_args.kwargs["parameters"] == {
            "source": {"type": "url", "uri": "https://example.com"},
            "user_id": str(_USER_ID),
            "run_extraction": True,
            "opik_trace_headers": None,
        }

    async def test_submission_failure_propagates(self, mocker) -> None:
        mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            side_effect=RuntimeError("Failed to reach API"),
        )

        with pytest.raises(RuntimeError, match="Failed to reach API"):
            await dispatch_online_pipeline(
                UrlSource(uri="https://example.com"), _USER_ID
            )

    async def test_validation_failure_raises_before_any_submit(self, mocker) -> None:
        mock_run = mocker.patch("tree.online.run_deployment", new_callable=AsyncMock)

        with pytest.raises(ValueError, match="Unsupported URL scheme"):
            await dispatch_online_pipeline(UrlSource(uri="notaurl"), _USER_ID)

        mock_run.assert_not_awaited()

    async def test_duplicate_short_circuits_without_dispatch(
        self, mocker, mock_find_one
    ) -> None:
        mock_find_one.return_value = _existing_document()
        mock_run = mocker.patch("tree.online.run_deployment", new_callable=AsyncMock)

        result = await dispatch_online_pipeline(
            UrlSource(uri="https://example.com/post"), _USER_ID
        )

        assert result == IngestReceipt(
            source_uri="https://example.com/post",
            duplicate=True,
            document_id="507f1f77bcf86cd799439012",
            flow_run_id=None,
            status="duplicate",
        )
        mock_run.assert_not_awaited()

    async def test_latent_row_is_not_a_duplicate(self, mocker, mock_find_one) -> None:
        mock_find_one.return_value = _existing_document(SourceType.LATENT)
        mock_run = mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            return_value=_flow_run(),
        )

        result = await dispatch_online_pipeline(
            FileSource(path="/tmp/notes.md", content="body"), _USER_ID
        )

        assert result == IngestReceipt(
            source_uri="file:///tmp/notes.md",
            duplicate=False,
            document_id=None,
            flow_run_id="run-1",
            status="scheduled",
        )
        mock_run.assert_awaited_once()
