import itertools
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import State, StateType
from pymongo.asynchronous.collection import AsyncCollection

from tree.data.conversation.conversation_pipeline import ingest_conversation
from tree.data.online_pipeline import (
    ConversationSource,
    FileSource,
    OnlineSource,
    UrlSource,
)
from tree.entities.documents import Document, SourceType
from tree.entities.extraction_audit import (
    ExtractionDroppedField,
    ExtractionRejection,
)
from tree.entities.memory import MemoryEntry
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
    """A flow run as ``run_deployment(timeout=0)`` returns it, created but not started."""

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
    return SimpleNamespace(id=PydanticObjectId(doc_id), source_type=source_type)


class TestDispatchOnlineIngest:
    @pytest.fixture
    def mock_find_one(self, mocker) -> AsyncMock:
        """The duplicate lookup before dispatch, which finds nothing by default."""

        return mocker.patch(
            "tree.online.Document.find_one", new_callable=AsyncMock, return_value=None
        )

    @pytest.fixture(autouse=True)
    def _no_existing_document(self, mock_find_one) -> None:
        """Every test in this class needs the lookup stubbed."""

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


_OWNER = PydanticObjectId("6a0000000000000000000001")
_STRANGER = PydanticObjectId("6a0000000000000000000002")
_REPLACED = PydanticObjectId("6b0000000000000000000001")
_NEIGHBOUR = PydanticObjectId("6b0000000000000000000002")
_FOREIGN = PydanticObjectId("6b0000000000000000000003")
_SESSION_URI = "claude-session://resumed"
_OLD_TEXT = "User: Ada leads the project."
_NEW_TEXT = f"{_OLD_TEXT}\n\nUser: Grace leads it now."
_SEEDED_AT = datetime(2026, 9, 12, tzinfo=UTC)
_SEEDED_MODELS = (Document, MemoryEntry, ExtractionRejection, ExtractionDroppedField)

_WRITE_METHODS = (
    "bulk_write",
    "delete_many",
    "delete_one",
    "find_one_and_delete",
    "find_one_and_replace",
    "find_one_and_update",
    "insert_many",
    "insert_one",
    "replace_one",
    "update_many",
    "update_one",
)


def _node(
    name: str,
    sources: list[PydanticObjectId],
    *,
    node_type: str = "person",
    user_id: PydanticObjectId = _OWNER,
) -> MemoryEntry:
    return MemoryEntry(
        id=f"{user_id}:{node_type}:{name}",
        user_id=user_id,
        kind="node",
        type=node_type,
        name=name,
        sources=sources,
        created_at=_SEEDED_AT,
        updated_at=_SEEDED_AT,
    )


def _edge(
    source: MemoryEntry,
    edge_type: str,
    target: MemoryEntry,
    sources: list[PydanticObjectId],
) -> MemoryEntry:
    return MemoryEntry(
        id=f"{source.id}|{edge_type}|{target.id}",
        user_id=source.user_id,
        kind="edge",
        type=edge_type,
        source_node_id=source.id,
        source_type=source.type,
        target_node_id=target.id,
        target_type=target.type,
        sources=sources,
        created_at=_SEEDED_AT,
        updated_at=_SEEDED_AT,
    )


def _audit_rows(
    user_id: PydanticObjectId, document_id: PydanticObjectId
) -> list[ExtractionRejection | ExtractionDroppedField]:
    row = {"user_id": user_id, "document_id": document_id, "timestamp": _SEEDED_AT}
    return [
        ExtractionRejection(**row, rejection_reason="unknown_type"),
        ExtractionDroppedField(
            **row, row_type="person", dropped_field="age", reason="unknown_field"
        ),
    ]


async def _clear() -> None:
    for model in _SEEDED_MODELS:
        await model.find({"user_id": {"$in": [_OWNER, _STRANGER]}}).delete()


async def _seed() -> None:
    """Store a conversation, what was extracted from it, and what it shares."""

    await _clear()
    ada = _node("ada", [_REPLACED])
    grace = _node("grace", [_REPLACED, _NEIGHBOUR])
    linus = _node("linus", [_NEIGHBOUR])
    owner = _node("self", [_REPLACED])
    chunk = _node(f"{_SESSION_URI}:p0", [_REPLACED], node_type="chunk")
    rows: list[Any] = [
        *(
            Document(
                id=document_id,
                user_id=user_id,
                source_type=SourceType.CONVERSATION,
                source_uri=source_uri,
                content=content,
            )
            for document_id, user_id, source_uri, content in (
                (_REPLACED, _OWNER, _SESSION_URI, _OLD_TEXT),
                (_NEIGHBOUR, _OWNER, "claude-session://neighbour", "User: Hi."),
                (_FOREIGN, _STRANGER, _SESSION_URI, _OLD_TEXT),
            )
        ),
        _node(_SESSION_URI, [_REPLACED], node_type="document"),
        chunk,
        ada,
        grace,
        linus,
        owner,
        _edge(chunk, "mentions", ada, [_REPLACED]),
        _edge(chunk, "mentions", grace, [_REPLACED]),
        _edge(ada, "same_as", grace, [_REPLACED, _NEIGHBOUR]),
        _edge(linus, "same_as", ada, []),
        _edge(owner, "same_as", grace, [_REPLACED, _NEIGHBOUR]),
        _edge(grace, "same_as", linus, [_NEIGHBOUR]),
        _edge(linus, "same_as", owner, []),
        _node("ada", [_FOREIGN], user_id=_STRANGER),
        *_audit_rows(_OWNER, _REPLACED),
        *_audit_rows(_OWNER, _NEIGHBOUR),
        *_audit_rows(_STRANGER, _FOREIGN),
    ]
    for row in rows:
        await row.insert()


async def _stored_rows() -> dict[str, list[dict[str, Any]]]:
    """Every row of both users, without the random ids and the ingest date."""

    stored = {}
    for model in _SEEDED_MODELS:
        rows = model.get_pymongo_collection().find(
            {"user_id": {"$in": [_OWNER, _STRANGER]}}, {"date": 0}
        )
        stored[model.Settings.name] = sorted(
            [
                {k: v for k, v in row.items() if k != "_id" or isinstance(v, str)}
                async for row in rows
            ],
            key=repr,
        )
    return stored


async def _submit_to_worker(**overrides: Any) -> str | None:
    return await online_pipeline(
        {
            "type": "conversation",
            "text": _NEW_TEXT,
            "title": "Resumed session",
            "session_uri": _SESSION_URI,
            **overrides,
        },
        _OWNER,
    )


class _Crash(Exception):
    """The worker dies here."""


@contextmanager
def _crash_at_write(number: int, *, landed: bool) -> Iterator[list[str]]:
    """Fail the ``number``-th database write, after it ``landed`` or instead of it.

    Yields the names of the writes seen so far.
    """

    writes: list[str] = []

    def crashing(name: str) -> Callable[..., Awaitable[Any]]:
        write = getattr(AsyncCollection, name)

        async def run(self: AsyncCollection, *args: Any, **kwargs: Any) -> Any:
            writes.append(name)
            if len(writes) != number:
                return await write(self, *args, **kwargs)
            if landed:
                await write(self, *args, **kwargs)
            raise _Crash(f"write {number}: {name}")

        return run

    with pytest.MonkeyPatch.context() as patch:
        for name in _WRITE_METHODS:
            patch.setattr(AsyncCollection, name, crashing(name))
        yield writes


@pytest.fixture
async def seeded() -> AsyncIterator[None]:
    await _seed()
    yield
    await _clear()


@pytest.mark.usefixtures("seeded")
class TestDispatchOfAStoredSource:
    @pytest.fixture(autouse=True)
    def mock_run(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.online.run_deployment",
            new_callable=AsyncMock,
            return_value=_flow_run(),
        )

    async def test_a_conversation_with_a_changed_text_starts_a_run(
        self, mock_run
    ) -> None:
        receipt = await dispatch_online_pipeline(
            ConversationSource(text=_NEW_TEXT, session_uri=_SESSION_URI), _OWNER
        )

        assert receipt == IngestReceipt(
            source_uri=_SESSION_URI,
            duplicate=False,
            flow_run_id="run-1",
            status="scheduled",
        )
        mock_run.assert_awaited_once()

    async def test_a_conversation_with_an_identical_text_is_a_duplicate(
        self, mock_run
    ) -> None:
        receipt = await dispatch_online_pipeline(
            ConversationSource(text=_OLD_TEXT, session_uri=_SESSION_URI), _OWNER
        )

        assert receipt == IngestReceipt(
            source_uri=_SESSION_URI,
            duplicate=True,
            document_id=str(_REPLACED),
            status="duplicate",
        )
        mock_run.assert_not_awaited()

    @pytest.mark.parametrize(
        ("source", "source_type", "source_uri"),
        [
            (
                UrlSource(uri="https://example.com/post"),
                SourceType.WEB,
                "https://example.com/post",
            ),
            (
                FileSource(path="/tmp/notes.md", content="changed"),
                SourceType.FILE,
                "file:///tmp/notes.md",
            ),
        ],
        ids=["url", "file"],
    )
    async def test_a_url_or_a_file_is_a_duplicate_whatever_its_text(
        self, mock_run, source: OnlineSource, source_type: SourceType, source_uri: str
    ) -> None:
        stored = await Document(
            user_id=_OWNER,
            source_type=source_type,
            source_uri=source_uri,
            content="original",
        ).insert()

        receipt = await dispatch_online_pipeline(source, _OWNER)

        assert receipt.duplicate is True
        assert receipt.document_id == str(stored.id)
        mock_run.assert_not_awaited()


@pytest.mark.usefixtures("seeded")
class TestReplaceOfAChangedConversation:
    @pytest.fixture(autouse=True)
    def _stub_infra(self, mocker) -> None:
        """Keep the real leaf, without the retries that would hide a crash."""

        mocker.patch("tree.online.init_mongodb", new_callable=AsyncMock)
        mocker.patch("tree.online.flush_opik")
        mocker.patch("tree.online.memory_extract_etl_worker", new_callable=AsyncMock)
        mocker.patch("tree.online.memory_indexing", new_callable=AsyncMock)
        mocker.patch(
            "tree.data.conversation.conversation_pipeline.ingest_conversation",
            ingest_conversation.with_options(retries=0),
        )

    async def test_only_the_new_version_is_left(self) -> None:
        document_id = await _submit_to_worker()

        documents = await Document.find(
            {"user_id": _OWNER, "source_uri": _SESSION_URI}
        ).to_list()
        assert [(str(doc.id), doc.content) for doc in documents] == [
            (document_id, _NEW_TEXT)
        ]
        assert await MemoryEntry.find({"sources": _REPLACED}).count() == 0
        assert await ExtractionRejection.find({"document_id": _REPLACED}).count() == 0
        assert (
            await ExtractionDroppedField.find({"document_id": _REPLACED}).count() == 0
        )

    async def test_the_rows_of_other_sources_and_users_survive(self) -> None:
        await _submit_to_worker()

        person = f"{_OWNER}:person"
        assert {
            row.id: row.sources
            for row in await MemoryEntry.find({"user_id": _OWNER}).to_list()
        } == {
            f"{person}:self": [],
            f"{person}:grace": [_NEIGHBOUR],
            f"{person}:linus": [_NEIGHBOUR],
            f"{person}:self|same_as|{person}:grace": [_NEIGHBOUR],
            f"{person}:grace|same_as|{person}:linus": [_NEIGHBOUR],
            f"{person}:linus|same_as|{person}:self": [],
        }
        foreign = await MemoryEntry.find({"user_id": _STRANGER}).to_list()
        assert [row.sources for row in foreign] == [[_FOREIGN]]
        for document_id in (_NEIGHBOUR, _FOREIGN):
            assert await Document.get(document_id) is not None
            for model in (ExtractionRejection, ExtractionDroppedField):
                assert await model.find({"document_id": document_id}).count() == 1

    @pytest.mark.parametrize("landed", [False, True], ids=["before", "after"])
    async def test_a_rerun_after_a_crash_at_any_write_ends_like_a_clean_run(
        self, landed: bool
    ) -> None:
        await _submit_to_worker()
        clean = await _stored_rows()

        for number in itertools.count(1):
            await _seed()
            with _crash_at_write(number, landed=landed) as writes, suppress(_Crash):
                await _submit_to_worker()
            if len(writes) < number:
                break
            await _submit_to_worker()
            assert await _stored_rows() == clean, (
                f"crash at write {number} of {writes}, landed={landed}"
            )

        assert number > 1

    async def test_an_identical_text_changes_nothing(self) -> None:
        before = await _stored_rows()

        assert await _submit_to_worker(text=_OLD_TEXT) is None

        assert await _stored_rows() == before

    @pytest.mark.parametrize(
        "invalid",
        [{"session_started_at": "2026-05-17T14:30:00"}, {"text": " \n"}],
        ids=["naive-session-start", "blank-text"],
    )
    async def test_an_invalid_new_version_keeps_the_stored_one(
        self, invalid: dict[str, str]
    ) -> None:
        before = await _stored_rows()

        with pytest.raises(ValueError):
            await _submit_to_worker(**invalid)

        assert await _stored_rows() == before
