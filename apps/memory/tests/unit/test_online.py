"""Unit tests for ``tree.online`` — the cross-pipeline realtime ingest flow.

Covers the ``online-pipeline`` flow (cold-start init, source coercion, inline
extraction + inline indexing), the edge validator, and
``dispatch_online_pipeline``'s single-path contract: submit the core deployment
fire-and-forget, report the new run's own state, let failures propagate. The
DATA-step router itself (``online_ingest``) is covered in
``tests/unit/data/test_online_pipeline.py``.
"""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import State, StateType

from tree.data.online_pipeline import ConversationSource, FileSource, UrlSource
from tree.entities.documents import Document, SourceType
from tree.entities.memory import MemoryEntry, NodeType, build_node_id
from tree.online import (
    MAX_SOURCE_PAYLOAD_BYTES,
    IngestReceipt,
    delete_changed_conversation,
    online_pipeline,
    dispatch_online_pipeline,
    validate_online_source,
)

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


def _flow_run(
    run_id: str = "run-1", state_type: StateType = StateType.SCHEDULED
) -> SimpleNamespace:
    """A just-CREATED flow run, as ``run_deployment(timeout=0)`` returns it."""

    return SimpleNamespace(id=run_id, state=State(type=state_type))


class TestDataEtlOnlineFlow:
    """``online-pipeline`` — ONE run: data step + inline extraction worker.

    A worker executes it cold, so it must init Mongo itself, coerce the
    JSON-serialized ``source`` dict back to the typed union, run the extraction
    WORKER inline (the fire-and-forget caller never sees the Document), and run
    the trailing ``memory_indexing`` flow inline too — since
    ``free-tier-deployments`` indexing is a subflow, not a submitted deployment run.
    """

    @pytest.fixture(autouse=True)
    def _stub_infra(self, mocker) -> None:
        mocker.patch("tree.online.init_mongodb", new_callable=AsyncMock)
        mocker.patch("tree.online.flush_opik")

    @pytest.fixture
    def mock_indexing(self, mocker) -> AsyncMock:
        """Stub the INLINE ``memory_indexing`` subflow (no Mongo, no Prefect run)."""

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
        mock_run = mocker.patch("tree.online.run_deployment", new_callable=AsyncMock)

        result = await online_pipeline(
            {"type": "url", "uri": "https://example.com"}, _USER_ID
        )

        # The dict round-trips to the typed union before hitting the router;
        # extraction AND indexing both run INLINE in this same run — no dispatch.
        assert result == "68a1"
        mock_ingest.assert_awaited_once_with(
            UrlSource(uri="https://example.com"), _USER_ID
        )
        mock_extract.assert_awaited_once_with(user_id=_USER_ID, document_ids=["68a1"])
        mock_indexing.assert_awaited_once_with(user_id=_USER_ID)
        mock_run.assert_not_awaited()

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

        # Fail-open (unchanged by going inline): the document + graph content are
        # durable; the indexing gap is WARNING-logged and covered by any later
        # indexing run.
        result = await online_pipeline(
            {"type": "url", "uri": "https://example.com"}, _USER_ID
        )

        assert result == "68a1"
        mock_indexing.assert_awaited_once()


class TestValidateOnlineSource:
    """Edge validation run BEFORE a fire-and-forget submit — pure, no I/O."""

    def test_accepts_a_valid_url_source(self) -> None:
        validate_online_source(UrlSource(uri="https://example.com/post"))

    def test_rejects_a_bad_url_scheme(self) -> None:
        with pytest.raises(ValueError, match="Unsupported URL scheme"):
            validate_online_source(UrlSource(uri="ftp://example.com/x"))

    def test_rejects_an_oversized_payload(self) -> None:
        # Flow-run parameters are capped server-side; oversized content must
        # fail synchronously with an actionable message, not a remote 4xx.
        big = FileSource(
            path="/tmp/big.md", content="x" * (MAX_SOURCE_PAYLOAD_BYTES + 1)
        )

        with pytest.raises(ValueError, match="parameter cap"):
            validate_online_source(big)


def _existing_document(
    source_type: SourceType = SourceType.WEB, doc_id: str = "507f1f77bcf86cd799439012"
) -> SimpleNamespace:
    """A Document row as the pre-flight ``find_one`` hands it back."""

    return SimpleNamespace(id=PydanticObjectId(doc_id), source_type=source_type)


class TestDispatchOnlineIngest:
    """The caller-edge dispatcher: one pre-flight lookup, then ONE submit path.

    ``online-pipeline`` is always registered, so dispatch simply requires a
    reachable Prefect API: no in-process fallback, and submission failures
    reach the caller instead of turning into a silent blocking local run. The
    **Ingest receipt** it answers carries the Document's natural key plus the
    duplicate verdict known at submit time (ADR-008 §1).
    """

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
            return_value=_flow_run(),
        )
        mock_flow = mocker.patch("tree.online.online_pipeline", new_callable=AsyncMock)

        result = await dispatch_online_pipeline(
            UrlSource(uri="https://example.com"), _USER_ID
        )

        # Fire-and-forget: timeout=0, JSON-serialized source, stringified
        # user_id, and the extraction chain delegated to the worker-side flow.
        assert result == IngestReceipt(
            source_uri="https://example.com",
            duplicate=False,
            document_id=None,
            flow_run_id="run-1",
            status="scheduled",
        )
        mock_find_one.assert_awaited_once_with(
            {"user_id": _USER_ID, "source_uri": "https://example.com"}
        )
        mock_run.assert_awaited_once()
        assert mock_run.await_args.args == ("online-pipeline/online-pipeline",)
        assert mock_run.await_args.kwargs["timeout"] == 0
        assert mock_run.await_args.kwargs["parameters"] == {
            "source": {"type": "url", "uri": "https://example.com"},
            "user_id": str(_USER_ID),
            "run_extraction": True,
            "opik_trace_headers": None,
        }
        mock_flow.assert_not_awaited()

    @pytest.mark.parametrize(
        ("state_type", "expected"),
        [(StateType.SCHEDULED, "scheduled"), (StateType.PENDING, "pending")],
    )
    async def test_status_reports_the_flow_runs_own_state(
        self, mocker, state_type: StateType, expected: str
    ) -> None:
        mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            return_value=_flow_run(state_type=state_type),
        )

        result = await dispatch_online_pipeline(
            UrlSource(uri="https://example.com"), _USER_ID
        )

        # The status is Prefect's own state for a dispatched run; the ingest
        # outcome lives in ``duplicate``.
        assert result.status == expected
        assert result.duplicate is False

    async def test_submission_failure_propagates(self, mocker) -> None:
        mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            side_effect=RuntimeError("Failed to reach API"),
        )
        mock_flow = mocker.patch("tree.online.online_pipeline", new_callable=AsyncMock)

        # No fallback swallows it: an unreachable API, a missing deployment or
        # bad parameters must surface to the caller.
        with pytest.raises(RuntimeError, match="Failed to reach API"):
            await dispatch_online_pipeline(
                UrlSource(uri="https://example.com"), _USER_ID
            )

        mock_flow.assert_not_awaited()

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

        # A submit-time duplicate answers with the id it already has and
        # dispatches NOTHING — no flow run, no worker time.
        assert result == IngestReceipt(
            source_uri="https://example.com/post",
            duplicate=True,
            document_id="507f1f77bcf86cd799439012",
            flow_run_id=None,
            status="duplicate",
        )
        mock_run.assert_not_awaited()

    async def test_latent_row_is_not_a_duplicate(self, mocker, mock_find_one) -> None:
        # A LATENT row is a placeholder the leaf UPGRADES in place, so the
        # source is still new: dispatch it and keep ``document_id`` unset.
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

    async def test_duplicate_is_logged_with_its_source_uri(
        self, mocker, mock_find_one, caplog
    ) -> None:
        mock_find_one.return_value = _existing_document()
        mocker.patch("tree.online.run_deployment", new_callable=AsyncMock)

        with caplog.at_level(logging.INFO, logger="tree.online"):
            await dispatch_online_pipeline(
                UrlSource(uri="https://example.com/post"), _USER_ID
            )

        assert "https://example.com/post" in caplog.text


class TestChangedConversationDispatch:
    """A stored conversation with different text is dispatched, not a duplicate."""

    @pytest.fixture
    def mock_run(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            return_value=_flow_run(),
        )

    async def test_changed_text_is_dispatched(self, mocker, mock_run) -> None:
        stored = _existing_document(SourceType.CONVERSATION)
        stored.content = "old text"
        mocker.patch(
            "tree.online.Document.find_one", new_callable=AsyncMock, return_value=stored
        )

        result = await dispatch_online_pipeline(
            ConversationSource(text="old text and more", session_uri="claude://s1"),
            _USER_ID,
        )

        assert result.duplicate is False
        assert result.document_id is None
        assert result.flow_run_id == "run-1"
        mock_run.assert_awaited_once()

    async def test_identical_text_stays_duplicate(self, mocker, mock_run) -> None:
        stored = _existing_document(SourceType.CONVERSATION)
        stored.content = "same text"
        mocker.patch(
            "tree.online.Document.find_one", new_callable=AsyncMock, return_value=stored
        )

        result = await dispatch_online_pipeline(
            ConversationSource(text="same text", session_uri="claude://s1"), _USER_ID
        )

        assert result.duplicate is True
        assert result.status == "duplicate"
        mock_run.assert_not_awaited()


class TestOnlinePipelineReplacesChangedConversation:
    @pytest.fixture(autouse=True)
    def _stub_infra(self, mocker) -> None:
        mocker.patch("tree.online.init_mongodb", new_callable=AsyncMock)
        mocker.patch("tree.online.flush_opik")
        mocker.patch("tree.online.memory_extract_etl_worker", new_callable=AsyncMock)
        mocker.patch("tree.online.memory_indexing", new_callable=AsyncMock)

    async def test_conversation_is_deleted_before_ingest(self, mocker) -> None:
        order: list[str] = []

        async def _delete(*_args) -> bool:
            order.append("delete")
            return True

        async def _ingest(*_args) -> MagicMock:
            order.append("ingest")
            return MagicMock(id="68a1")

        mocker.patch("tree.online.delete_changed_conversation", side_effect=_delete)
        mocker.patch("tree.online.online_ingest", side_effect=_ingest)

        await online_pipeline(
            {"type": "conversation", "text": "new", "session_uri": "claude://s1"},
            _USER_ID,
        )

        assert order == ["delete", "ingest"]

    async def test_other_sources_delete_nothing(self, mocker) -> None:
        delete = mocker.patch(
            "tree.online.delete_changed_conversation", new_callable=AsyncMock
        )
        mocker.patch(
            "tree.online.online_ingest",
            new_callable=AsyncMock,
            return_value=MagicMock(id="68a1"),
        )

        await online_pipeline({"type": "url", "uri": "https://example.com"}, _USER_ID)

        delete.assert_not_awaited()


_SESSION = "claude-session://replace-test"


def _row(user_id: PydanticObjectId, row_id: str, sources: list, **extra) -> dict:
    now = datetime.now(tz=UTC)
    return {
        "_id": row_id,
        "user_id": user_id,
        "kind": "node",
        "type": "chunk",
        "sources": sources,
        "created_at": now,
        "updated_at": now,
        **extra,
    }


class TestDeleteChangedConversation:
    """Real Mongo: the delete is user-scoped, keeps shared data, repeats safely."""

    async def _seed(self):
        user = PydanticObjectId()
        other_user = PydanticObjectId()
        old = Document(
            source_type=SourceType.CONVERSATION,
            source_uri=_SESSION,
            user_id=user,
            content="old text",
        )
        await old.insert()
        other_doc = Document(
            source_type=SourceType.CONVERSATION,
            source_uri="claude-session://other",
            user_id=user,
            content="other",
        )
        await other_doc.insert()
        foreign = Document(
            source_type=SourceType.CONVERSATION,
            source_uri=_SESSION,
            user_id=other_user,
            content="old text",
        )
        await foreign.insert()

        only = f"{user}:person:only-old"
        shared = f"{user}:person:shared"
        self_id = build_node_id(user, NodeType.PERSON, "self")
        survivor = f"{user}:person:survivor"
        rows = [
            _row(user, f"{user}:chunk:{_SESSION}:p0", [old.id]),
            _row(user, only, [old.id], type="person"),
            _row(user, shared, [old.id, other_doc.id], type="person"),
            _row(user, self_id, [old.id], type="person"),
            _row(user, survivor, [other_doc.id], type="person"),
            _row(
                user,
                f"{only}|related_to|{shared}",
                [old.id, other_doc.id],
                kind="edge",
                type="related_to",
                source_node_id=only,
                target_node_id=shared,
            ),
            _row(
                user,
                f"{shared}|related_to|{survivor}",
                [other_doc.id],
                kind="edge",
                type="related_to",
                source_node_id=shared,
                target_node_id=survivor,
            ),
            _row(
                other_user,
                f"{other_user}:chunk:{_SESSION}:p0",
                [foreign.id],
            ),
        ]
        await MemoryEntry.get_pymongo_collection().insert_many(rows)
        return user, other_user, old, other_doc, foreign, rows

    async def _cleanup(self, *users) -> None:
        await MemoryEntry.get_pymongo_collection().delete_many(
            {"user_id": {"$in": list(users)}}
        )
        await Document.find({"user_id": {"$in": list(users)}}).delete()

    async def test_replaces_only_this_users_changed_conversation(self) -> None:
        user, other_user, old, other_doc, foreign, rows = await self._seed()
        try:
            source = ConversationSource(text="old text, longer", session_uri=_SESSION)

            assert await delete_changed_conversation(source, user) is True

            collection = MemoryEntry.get_pymongo_collection()
            remaining = {
                row["_id"]: row async for row in collection.find({"user_id": user})
            }
            self_id = build_node_id(user, NodeType.PERSON, "self")
            assert set(remaining) == {
                f"{user}:person:shared",
                self_id,
                f"{user}:person:survivor",
                f"{user}:person:shared|related_to|{user}:person:survivor",
            }
            assert remaining[f"{user}:person:shared"]["sources"] == [other_doc.id]
            assert remaining[self_id]["sources"] == []
            assert (
                await Document.find_one({"user_id": user, "source_uri": _SESSION})
                is None
            )
            assert await Document.get(other_doc.id) is not None
            assert await Document.get(foreign.id) is not None
            assert await collection.count_documents({"user_id": other_user}) == 1
        finally:
            await self._cleanup(user, other_user)

    async def test_is_repeat_safe(self) -> None:
        user, other_user, *_ = await self._seed()
        try:
            source = ConversationSource(text="old text, longer", session_uri=_SESSION)

            assert await delete_changed_conversation(source, user) is True
            assert await delete_changed_conversation(source, user) is False
        finally:
            await self._cleanup(user, other_user)

    async def test_identical_text_deletes_nothing(self) -> None:
        user, other_user, old, *_ = await self._seed()
        try:
            source = ConversationSource(text="old text", session_uri=_SESSION)

            assert await delete_changed_conversation(source, user) is False

            assert await Document.get(old.id) is not None
            assert (
                await MemoryEntry.get_pymongo_collection().count_documents(
                    {"user_id": user}
                )
                == 7
            )
        finally:
            await self._cleanup(user, other_user)

    async def test_naive_session_started_at_keeps_the_stored_version(
        self, mocker
    ) -> None:
        mocker.patch("tree.online.init_mongodb", new_callable=AsyncMock)
        mocker.patch("tree.online.flush_opik")
        user, other_user, old, *_ = await self._seed()
        try:
            with pytest.raises(ValueError):
                await online_pipeline(
                    {
                        "type": "conversation",
                        "text": "old text, longer",
                        "session_uri": _SESSION,
                        "session_started_at": "2026-05-17T14:30:00",
                    },
                    user,
                )

            assert await Document.get(old.id) is not None
            assert (
                await MemoryEntry.get_pymongo_collection().count_documents(
                    {"user_id": user}
                )
                == 7
            )
        finally:
            await self._cleanup(user, other_user)

    async def test_nothing_stored_deletes_nothing(self) -> None:
        source = ConversationSource(text="fresh", session_uri="claude-session://new")

        assert await delete_changed_conversation(source, PydanticObjectId()) is False
