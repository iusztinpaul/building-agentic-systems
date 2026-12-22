from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pydantic import SecretStr
from pytest_mock import MockerFixture

import tree.data.youtube.youtube_pipeline as youtube_pipeline
from tree.config.settings import settings
from tree.data.youtube.types import FetchedTranscript, VideoMetadata
from tree.data.youtube.youtube_pipeline import ingest_youtube_video
from tree.entities.documents import Document

_VIDEO_ID = "eYaWxljC4sA"
_URL = f"https://www.youtube.com/watch?v={_VIDEO_ID}"
_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def load(mocker: MockerFixture) -> AsyncMock:
    """The write of each Document; its first argument is what gets stored."""

    return mocker.patch.object(
        youtube_pipeline,
        "load_video_document",
        new_callable=AsyncMock,
        side_effect=lambda doc: doc,
    )


@pytest.fixture
def oembed(mocker: MockerFixture) -> AsyncMock:
    return mocker.patch.object(
        youtube_pipeline,
        "fetch_oembed_metadata",
        new_callable=AsyncMock,
        return_value={"title": "Hello", "author_name": "Channel"},
    )


@pytest.fixture
def brightdata(mocker: MockerFixture) -> AsyncMock:
    mocker.patch.object(settings, "brightdata_api_key", SecretStr("key"))
    fetcher = mocker.patch.object(
        youtube_pipeline, "BrightDataTranscriptFetcher"
    ).return_value
    fetcher.fetch_many = AsyncMock(
        return_value=[
            FetchedTranscript(
                metadata=VideoMetadata(video_id=_VIDEO_ID),
                segments=[],
                plain_text="spoken words",
            )
        ]
    )
    return fetcher.fetch_many


async def test_a_video_is_stored_under_its_canonical_url_with_oembed_metadata(
    load: AsyncMock, oembed: AsyncMock, brightdata: AsyncMock
) -> None:
    doc = await ingest_youtube_video.fn(f"https://youtu.be/{_VIDEO_ID}", _USER_ID)

    assert isinstance(doc, Document)
    assert doc.source_uri == _URL
    assert doc.user_id == _USER_ID
    assert (doc.title, doc.authors) == ("Hello", ["Channel"])
    assert doc.content == "spoken words"
    oembed.assert_awaited_once_with(_URL)
    brightdata.assert_awaited_once_with([_URL])


async def test_an_already_ingested_video_yields_nothing(
    load: AsyncMock, oembed: AsyncMock, brightdata: AsyncMock
) -> None:
    load.side_effect = None
    load.return_value = None

    assert await ingest_youtube_video.fn(_URL, _USER_ID) is None


async def test_an_unresolvable_input_only_stores_a_failure_row(
    load: AsyncMock, oembed: AsyncMock, brightdata: AsyncMock
) -> None:
    assert await ingest_youtube_video.fn("https://example.com/x", _USER_ID) is None

    [stored] = [call.args[0] for call in load.await_args_list]
    assert stored.source_uri == "https://example.com/x"
    assert stored.content is None
    assert stored.ingest_error.startswith("invalid_url:")
    oembed.assert_not_awaited()
    brightdata.assert_not_awaited()
