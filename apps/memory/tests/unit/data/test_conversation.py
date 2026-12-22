from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pymongo.errors import DuplicateKeyError
from pytest_mock import MockerFixture

from tree.data.conversation.conversation import (
    conversation_source_uri,
    load_conversation_document,
)

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def documents(mocker: MockerFixture) -> SimpleNamespace:
    """The ``documents`` collection: empty, accepting every insert."""

    target = "tree.data.conversation.conversation.Document"
    return SimpleNamespace(
        find_one=mocker.patch(
            f"{target}.find_one", new_callable=AsyncMock, return_value=None
        ),
        insert=mocker.patch(f"{target}.insert", new_callable=AsyncMock),
    )


class TestConversationSourceUri:
    @given(first=st.text(max_size=50), second=st.text(max_size=50))
    def test_without_a_session_the_uri_identifies_the_text(
        self, first: str, second: str
    ) -> None:
        first_uri = conversation_source_uri(first, None)
        second_uri = conversation_source_uri(second, None)

        assert first_uri.startswith("conversation://")
        assert (first_uri == second_uri) == (first == second)

    def test_a_session_uri_is_used_verbatim(self) -> None:
        assert (
            conversation_source_uri("text", "claude-session://abc")
            == "claude-session://abc"
        )

    @pytest.mark.parametrize("session_uri", ["", "   "], ids=["empty", "whitespace"])
    def test_a_blank_session_uri_raises(self, session_uri: str) -> None:
        with pytest.raises(ValueError, match="session_uri"):
            conversation_source_uri("text", session_uri)


class TestLoadConversationDocument:
    @pytest.mark.parametrize("text", ["", "\n\t  "], ids=["empty", "whitespace"])
    async def test_blank_text_raises(
        self, documents: SimpleNamespace, text: str
    ) -> None:
        with pytest.raises(ValueError, match="empty"):
            await load_conversation_document(text, _USER_ID)

        documents.insert.assert_not_awaited()

    @pytest.mark.parametrize(
        "session_uri", [None, "claude-session://abc"], ids=["hash", "session"]
    )
    async def test_a_new_conversation_is_inserted(
        self, documents: SimpleNamespace, session_uri: str | None
    ) -> None:
        doc = await load_conversation_document(
            "Alice likes Python.", _USER_ID, session_uri=session_uri
        )

        assert doc is not None
        documents.insert.assert_awaited_once()
        assert doc.user_id == _USER_ID
        assert doc.source_uri == conversation_source_uri(
            "Alice likes Python.", session_uri
        )
        assert doc.content == "Alice likes Python."
        assert doc.title.startswith("Conversation ")
        assert doc.metadata == {}

    async def test_a_custom_title_wins_over_the_default(
        self, documents: SimpleNamespace
    ) -> None:
        doc = await load_conversation_document("Text", _USER_ID, title="My Title")

        assert doc is not None
        assert doc.title == "My Title"

    async def test_a_duplicate_of_the_same_user_is_skipped(
        self, documents: SimpleNamespace
    ) -> None:
        documents.find_one.return_value = MagicMock()

        result = await load_conversation_document(
            "Already ingested.", _USER_ID, session_uri="claude-session://abc"
        )

        assert result is None
        documents.find_one.assert_awaited_once_with(
            {"user_id": _USER_ID, "source_uri": "claude-session://abc"}
        )
        documents.insert.assert_not_awaited()

    async def test_losing_the_insert_race_is_a_clean_skip(
        self, documents: SimpleNamespace
    ) -> None:
        documents.insert.side_effect = DuplicateKeyError("duplicate")

        assert await load_conversation_document("Race text.", _USER_ID) is None


class TestSessionStartedAt:
    async def test_a_naive_datetime_raises(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            await load_conversation_document(
                "Alice likes Python.",
                _USER_ID,
                session_started_at=datetime(2026, 5, 17, 14, 30),
            )

    @pytest.mark.parametrize(
        "tz", [UTC, timezone(timedelta(hours=2))], ids=["utc", "plus-two"]
    )
    async def test_an_aware_datetime_is_stored_in_utc(
        self, documents: SimpleNamespace, tz: timezone
    ) -> None:
        started_at = datetime(2026, 5, 17, 14, 30, tzinfo=tz)

        doc = await load_conversation_document(
            "Alice likes Python.", _USER_ID, session_started_at=started_at
        )

        assert doc is not None
        stored = doc.metadata["session_started_at"]
        assert stored == started_at
        assert stored.tzinfo is UTC
