from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import AsyncMock

import httpx
import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pymongo.errors import DuplicateKeyError
from pytest_mock import MockerFixture

from tree.data.youtube.types import FetchedTranscript, VideoMetadata
from tree.data.youtube.youtube import (
    build_document,
    build_failure_document,
    canonical_video_url,
    extract_channel_id_from_rss_url,
    extract_video_id,
    extract_video_url,
    feed_entry_to_metadata,
    fetch_feed,
    load_video_document,
    parse_oembed_metadata,
)
from tree.entities.documents import Document, SourceType

_VIDEO_ID = "eYaWxljC4sA"
_URL = f"https://www.youtube.com/watch?v={_VIDEO_ID}"
_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_PUBLISHED = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
_FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id=UCfoo"


class TestVideoUrls:
    @given(video_id=st.from_regex(r"[A-Za-z0-9_-]{11}", fullmatch=True))
    def test_every_url_shape_shares_one_canonical_url(self, video_id: str) -> None:
        shapes = [
            video_id,
            f"https://www.youtube.com/watch?v={video_id}",
            f"https://WWW.YouTube.com/watch?v={video_id}",
            f"https://m.youtube.com/watch?feature=share&v={video_id}&t=10s",
            f"https://youtu.be/{video_id}?si=abc",
            f"https://www.youtube.com/shorts/{video_id}/",
            f"https://www.youtube.com/embed/{video_id}?start=3",
        ]

        assert {extract_video_id(shape) for shape in shapes} == {video_id}
        assert extract_video_id(canonical_video_url(video_id)) == video_id

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "abcdefghij",
            "not-a-url",
            f"https://example.com/watch?v={_VIDEO_ID}",
            f"https://youtube.com.evil.example/watch?v={_VIDEO_ID}",
            f"https://www.youtube.com/watch?v={_VIDEO_ID}x",
            "https://www.youtube.com/@channel",
        ],
    )
    def test_anything_else_has_no_video_id(self, url: str) -> None:
        assert extract_video_id(url) is None

    @pytest.mark.parametrize(
        ("url", "channel_id"),
        [
            (_FEED_URL, "UCfoo"),
            (_URL, None),
            ("https://www.youtube.com/feeds/videos.xml", None),
            ("https://example.com/feeds/videos.xml?channel_id=UCfoo", None),
            ("", None),
        ],
    )
    def test_channel_id_of_an_rss_url(self, url: str, channel_id: str | None) -> None:
        assert extract_channel_id_from_rss_url(url) == channel_id


class TestFeedEntries:
    @pytest.mark.parametrize(
        ("entry", "url"),
        [
            ({"yt_videoid": _VIDEO_ID, "link": "https://example.com/x"}, _URL),
            ({"yt_videoid": "tooshort", "link": f"https://youtu.be/{_VIDEO_ID}"}, _URL),
            ({"link": f"https://youtu.be/{_VIDEO_ID}"}, _URL),
            ({"yt_videoid": "tooshort", "link": "https://example.com/x"}, None),
            ({}, None),
        ],
    )
    def test_video_url(self, entry: dict[str, str], url: str | None) -> None:
        assert extract_video_url(entry) == url

    def test_metadata_comes_from_the_entry(self) -> None:
        metadata = feed_entry_to_metadata(
            {
                "yt_videoid": _VIDEO_ID,
                "yt_channelid": "UCfoo",
                "title": "Hello",
                "author": "Channel",
                "published": "2024-01-02T05:04:05+02:00",
            }
        )

        assert metadata == VideoMetadata(
            video_id=_VIDEO_ID,
            title="Hello",
            channel="Channel",
            channel_id="UCfoo",
            publish_date=_PUBLISHED,
        )

    @pytest.mark.parametrize(
        ("published", "expected"),
        [
            ("Tue, 02 Jan 2024 03:04:05 +0000", _PUBLISHED),
            ("2024-01-02T03:04:05", _PUBLISHED),
            ("not-a-date", None),
            (None, None),
        ],
        ids=["rfc-2822", "naive-is-utc", "garbage", "missing"],
    )
    def test_publish_date_is_utc_or_unknown(
        self, published: str | None, expected: datetime | None
    ) -> None:
        metadata = feed_entry_to_metadata({"link": _URL, "published": published})

        assert metadata.video_id == _VIDEO_ID
        assert metadata.publish_date == expected

    def test_an_entry_without_a_video_id_has_no_metadata(self) -> None:
        with pytest.raises(ValueError, match="no resolvable video id"):
            feed_entry_to_metadata({"link": "https://example.com/x"})


class TestFetchFeed:
    _ENTRY = (
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:yt="http://www.youtube.com/xml/schemas/2015"><entry>'
        f"<yt:videoId>{_VIDEO_ID}</yt:videoId><title>Hello</title></entry>"
    )

    def _serve(self, mocker: MockerFixture, response: httpx.Response) -> None:
        mocker.patch(
            "tree.data.youtube.youtube.httpx.AsyncClient",
            partial(
                httpx.AsyncClient, transport=httpx.MockTransport(lambda _: response)
            ),
        )

    @pytest.mark.parametrize(
        ("body", "video_ids"),
        [
            (f"{_ENTRY}</feed>", [_VIDEO_ID]),
            (f"{_ENTRY}<broken", [_VIDEO_ID]),
            ('<feed xmlns="http://www.w3.org/2005/Atom"></feed>', []),
        ],
        ids=["valid", "malformed-after-an-entry", "empty"],
    )
    async def test_returns_every_entry_it_can_read(
        self, mocker: MockerFixture, body: str, video_ids: list[str]
    ) -> None:
        self._serve(mocker, httpx.Response(200, text=body))

        entries = await fetch_feed(_FEED_URL)

        assert [entry["yt_videoid"] for entry in entries] == video_ids

    @pytest.mark.parametrize(
        ("response", "error"),
        [
            (httpx.Response(404), httpx.HTTPStatusError),
            (httpx.Response(200, text="<not xml"), ValueError),
        ],
        ids=["http-error", "unreadable"],
    )
    async def test_a_feed_that_cannot_be_read_raises(
        self, mocker: MockerFixture, response: httpx.Response, error: type[Exception]
    ) -> None:
        self._serve(mocker, response)

        with pytest.raises(error):
            await fetch_feed(_FEED_URL)


@pytest.mark.parametrize(
    ("payload", "title", "channel"),
    [
        ({"title": "Hello", "author_name": "Channel"}, "Hello", "Channel"),
        ({"title": "", "author_name": ""}, None, None),
        ({}, None, None),
    ],
)
def test_oembed_metadata(
    payload: dict[str, str], title: str | None, channel: str | None
) -> None:
    assert parse_oembed_metadata(payload, video_id=_VIDEO_ID) == VideoMetadata(
        video_id=_VIDEO_ID, title=title, channel=channel
    )


class TestBuildDocument:
    def _build(self, metadata: VideoMetadata, text: str = "spoken words") -> Document:
        return build_document(
            video_id=_VIDEO_ID,
            metadata=metadata,
            transcript=FetchedTranscript(
                metadata=VideoMetadata(video_id=_VIDEO_ID),
                segments=[],
                plain_text=text,
            ),
            user_id=_USER_ID,
        )

    def test_the_transcript_is_the_content(self) -> None:
        doc = self._build(
            VideoMetadata(
                video_id=_VIDEO_ID,
                title="Hello",
                channel="Channel",
                publish_date=_PUBLISHED,
            )
        )

        assert doc.source_type == SourceType.YOUTUBE
        assert doc.source_uri == _URL
        assert doc.user_id == _USER_ID
        assert doc.content == "spoken words"
        assert (doc.title, doc.summary) == ("Hello", "Hello")
        assert doc.authors == ["Channel"]
        assert doc.date == _PUBLISHED

    def test_unknown_metadata_falls_back_to_the_video(self) -> None:
        text = "word " * 200

        doc = self._build(VideoMetadata(video_id=_VIDEO_ID), text)

        assert doc.title is not None
        assert _VIDEO_ID in doc.title
        assert doc.summary
        assert text.startswith(doc.summary)
        assert len(doc.summary) < len(text)
        assert doc.authors == []
        assert doc.date is not None
        assert datetime.now(tz=UTC) - doc.date < timedelta(minutes=1)


class TestBuildFailureDocument:
    """``content=None`` is what keeps a failure row out of extraction."""

    def test_keeps_the_known_metadata(self) -> None:
        doc = build_failure_document(
            source_uri=_URL,
            metadata=VideoMetadata(
                video_id=_VIDEO_ID,
                title="Hello",
                channel="Channel",
                publish_date=_PUBLISHED,
            ),
            ingest_error="no_transcript: x",
            user_id=_USER_ID,
        )

        assert doc.source_type == SourceType.YOUTUBE
        assert doc.source_uri == _URL
        assert doc.user_id == _USER_ID
        assert (doc.title, doc.authors, doc.date) == ("Hello", ["Channel"], _PUBLISHED)
        assert doc.content is None
        assert doc.ingest_error == "no_transcript: x"

    def test_an_unresolvable_input_is_keyed_on_itself(self) -> None:
        doc = build_failure_document(
            source_uri="pls transcribe this",
            metadata=None,
            ingest_error="invalid_url: x",
            user_id=_USER_ID,
        )

        assert doc.source_uri == "pls transcribe this"
        assert (doc.title, doc.authors, doc.date) == (None, [], None)
        assert doc.content is None


class TestLoadVideoDocument:
    @pytest.fixture
    def documents(self, mocker: MockerFixture) -> AsyncMock:
        """The ``documents`` collection, empty until ``find_one`` is told otherwise."""

        collection = AsyncMock()
        collection.find_one.return_value = None
        for method in ("find_one", "insert", "replace"):
            mocker.patch.object(Document, method, getattr(collection, method))
        return collection

    def _doc(
        self,
        source_type: SourceType = SourceType.YOUTUBE,
        *,
        ingest_error: str | None = None,
    ) -> Document:
        return Document(
            id=PydanticObjectId(),
            source_type=source_type,
            source_uri=_URL,
            user_id=_USER_ID,
            ingest_error=ingest_error,
        )

    async def test_a_new_video_is_inserted(self, documents: AsyncMock) -> None:
        doc = self._doc()

        assert await load_video_document(doc) is doc

        documents.find_one.assert_awaited_once_with(
            {"user_id": _USER_ID, "source_uri": _URL}
        )
        documents.insert.assert_awaited_once()

    @pytest.mark.parametrize(
        ("source_type", "ingest_error"),
        [(SourceType.YOUTUBE, "no_transcript: x"), (SourceType.LATENT, None)],
        ids=["failed-earlier", "latent"],
    )
    async def test_a_replaceable_row_is_replaced_in_place(
        self, documents: AsyncMock, source_type: SourceType, ingest_error: str | None
    ) -> None:
        existing = self._doc(source_type, ingest_error=ingest_error)
        documents.find_one.return_value = existing
        doc = self._doc()

        assert await load_video_document(doc) is doc

        assert doc.id == existing.id
        documents.replace.assert_awaited_once()
        documents.insert.assert_not_awaited()

    async def test_an_ingested_video_is_skipped(self, documents: AsyncMock) -> None:
        documents.find_one.return_value = self._doc()

        assert await load_video_document(self._doc()) is None

        documents.replace.assert_not_awaited()
        documents.insert.assert_not_awaited()

    async def test_losing_the_insert_race_is_a_skip(self, documents: AsyncMock) -> None:
        """A feed and a loose source can hold the same video in one batch."""

        documents.insert.side_effect = DuplicateKeyError("dup")

        assert await load_video_document(self._doc()) is None
