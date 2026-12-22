"""``Document``: the clean ``source_uri`` and its uniqueness per user."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from tree.entities.documents import Document, SourceType, clean_source_uri

_IDENTITY_PARAMS = ["v=abc123", "id=4012", "q=a%20b", "flag", "empty=", "site=x"]
_TRACKING_PARAMS = [
    "utm_source=x",
    "UTM_campaign=b",
    "fbclid=1",
    "gclid=2",
    "dclid=3",
    "msclkid=4",
    "mc_cid=5",
    "mc_eid=6",
    "igshid=7",
    "si=share",
]


class TestCleanSourceUri:
    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("HTTPS://X.com/Post?utm_source=x&id=7#top", "https://x.com/Post?id=7"),
            ("https://youtu.be/abc?si=share", "https://youtu.be/abc"),
            ("  https://x.com/p  ", "https://x.com/p"),
        ],
        ids=["mixed", "youtube-share", "whitespace"],
    )
    def test_drops_how_the_link_was_shared(self, raw: str, clean: str) -> None:
        assert clean_source_uri(raw) == clean

    @given(
        st.lists(
            st.one_of(
                st.sampled_from(_IDENTITY_PARAMS), st.sampled_from(_TRACKING_PARAMS)
            ),
            max_size=8,
        )
    )
    def test_keeps_exactly_the_identity_params_in_order(
        self, params: list[str]
    ) -> None:
        cleaned = clean_source_uri(f"https://x.com/Post?{'&'.join(params)}#top")

        kept = cleaned.partition("?")[2]
        expected = [param for param in params if param in _IDENTITY_PARAMS]
        assert kept == "&".join(expected)
        assert clean_source_uri(cleaned) == cleaned

    @pytest.mark.parametrize(
        "uri",
        [
            "file:///notes/plan#1.md",
            "conversation://0123456789abcdef",
            "claude-session://abc?utm_source=x",
            "/tmp/a.md",
        ],
    )
    def test_leaves_non_http_uris_unchanged(self, uri: str) -> None:
        assert clean_source_uri(uri) == uri


async def test_a_uri_is_stored_once_per_user_whatever_its_source_type() -> None:
    uri = f"https://x.com/{uuid4()}"
    owner, other = PydanticObjectId(), PydanticObjectId()

    def _document(user_id: PydanticObjectId, source_type: SourceType) -> Document:
        shared = f"{uri}?utm_source={source_type}"
        return Document(user_id=user_id, source_uri=shared, source_type=source_type)

    try:
        await _document(owner, SourceType.LATENT).insert()
        await _document(other, SourceType.LATENT).insert()

        with pytest.raises(DuplicateKeyError):
            await _document(owner, SourceType.WEB).insert()
    finally:
        await Document.find({"source_uri": uri}).delete()


async def test_a_naive_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Document(
            source_type=SourceType.WEB,
            source_uri="https://example.com",
            user_id=PydanticObjectId(),
            date=datetime(2026, 1, 1),
        )
