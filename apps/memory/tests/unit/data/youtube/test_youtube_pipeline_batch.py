from collections.abc import Iterable
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pydantic import SecretStr
from pytest_mock import MockerFixture

import tree.data.youtube.youtube_pipeline as youtube_pipeline
import tree.data.youtube.youtube_pipeline_batch as batch_pipeline
from tree.config.app_config import DataConfig, app_config
from tree.config.settings import settings
from tree.config.sources import YouTubeRssSource, YouTubeVideoSource
from tree.data.batch import track_item_failures
from tree.data.web.web_scraper_api import BrightDataTimeoutError
from tree.data.youtube.types import FetchedTranscript, VideoMetadata
from tree.data.youtube.youtube_pipeline_batch import ingest_youtube_batch
from tree.entities.documents import Document

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_IDS = [f"vid{i:08d}" for i in range(5)]


def _url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _videos(video_ids: Iterable[str]) -> list[YouTubeRssSource | YouTubeVideoSource]:
    return [YouTubeVideoSource(uri=_url(video_id)) for video_id in video_ids]


class _World:
    """Every boundary of the batch flow, with ``failing`` naming what is down.

    ``failing`` holds feed URLs, ``oembed:``/``load:`` + video id, and
    ``brightdata:`` + the video id that sinks its whole collection.
    """

    def __init__(self) -> None:
        self.feeds: dict[str, list[str]] = {}
        self.failing: set[str] = set()
        self.events: list[str] = []
        self.gemini_requests: list[list[str]] = []
        self.stored: list[Document] = []

    async def fetch_rss_feed(self, feed_url: str) -> list[dict[str, str]]:
        if feed_url in self.failing:
            raise RuntimeError("feed is down")
        return [
            {"yt_videoid": video_id, "title": "from feed"}
            for video_id in self.feeds[feed_url]
        ]

    async def fetch_oembed_metadata(self, url: str) -> dict[str, str]:
        if f"oembed:{url[-11:]}" in self.failing:
            raise RuntimeError("oEmbed is down")
        return {"title": "from oEmbed"}

    async def brightdata(self, urls: list[str]) -> list[FetchedTranscript | None]:
        self.events.append("fetch " + " ".join(url[-1] for url in urls))
        if any(f"brightdata:{url[-11:]}" in self.failing for url in urls):
            raise BrightDataTimeoutError("still running")
        return self._transcripts(urls)

    async def gemini(self, urls: list[str]) -> list[FetchedTranscript | None]:
        self.gemini_requests.append(urls)
        return self._transcripts(urls)

    async def load_video_document(self, doc: Document) -> Document:
        self.events.append(f"load {doc.source_uri[-1]}")
        if f"load:{doc.source_uri[-11:]}" in self.failing:
            raise RuntimeError("load failed")
        self.stored.append(doc)
        return doc

    @staticmethod
    def _transcripts(urls: list[str]) -> list[FetchedTranscript | None]:
        return [
            FetchedTranscript(
                metadata=VideoMetadata(video_id=url[-11:]),
                segments=[],
                plain_text="spoken words",
            )
            for url in urls
        ]


@pytest.fixture
def world(mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> _World:
    """Two videos per chunk, both transcript backends configured."""

    world = _World()
    monkeypatch.setattr(app_config, "data", DataConfig(batch_size=2))
    mocker.patch.object(settings, "brightdata_api_key", SecretStr("key"))
    mocker.patch.object(settings, "google_api_key", SecretStr("key"))
    mocker.patch.object(batch_pipeline, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(batch_pipeline, "fetch_rss_feed", world.fetch_rss_feed)
    for name in ("fetch_oembed_metadata", "load_video_document"):
        mocker.patch.object(youtube_pipeline, name, getattr(world, name))
    for name, fetch_many in (
        ("BrightDataTranscriptFetcher", world.brightdata),
        ("GeminiTranscriptFetcher", world.gemini),
    ):
        mocker.patch.object(youtube_pipeline, name).return_value.fetch_many = fetch_many
    return world


async def test_feed_and_loose_videos_share_chunks_stored_one_at_a_time(
    world: _World,
) -> None:
    world.feeds = {"feed://a": _IDS[:2], "feed://b": _IDS[2:3]}

    result = await ingest_youtube_batch.fn(
        [
            *_videos(_IDS[3:]),
            YouTubeRssSource(uri="feed://a"),
            YouTubeRssSource(uri="feed://b"),
        ],
        _USER_ID,
    )

    assert world.events == [
        "fetch 0 1",
        "load 0",
        "load 1",
        "fetch 2 3",
        "load 2",
        "load 3",
        "fetch 4",
        "load 4",
    ]
    assert [(doc.source_uri, doc.title) for doc in result] == [
        (_url(_IDS[0]), "from feed"),
        (_url(_IDS[1]), "from feed"),
        (_url(_IDS[2]), "from feed"),
        (_url(_IDS[3]), "from oEmbed"),
        (_url(_IDS[4]), "from oEmbed"),
    ]
    assert {doc.user_id for doc in result} == {_USER_ID}


async def test_max_items_keeps_the_first_videos_of_its_own_feed(
    world: _World,
) -> None:
    world.feeds = {"feed://capped": _IDS[:3], "feed://whole": _IDS[3:]}

    result = await ingest_youtube_batch.fn(
        [
            YouTubeRssSource(uri="feed://capped", max_items=1),
            YouTubeRssSource(uri="feed://whole"),
        ],
        _USER_ID,
    )

    assert [doc.source_uri for doc in result] == [
        _url(_IDS[0]),
        _url(_IDS[3]),
        _url(_IDS[4]),
    ]


async def test_each_failure_only_costs_its_own_items(world: _World) -> None:
    world.feeds = {"feed://ok": ["not-an-id", _IDS[0]]}
    world.failing = {"feed://down", f"oembed:{_IDS[1]}", f"load:{_IDS[2]}"}

    with track_item_failures() as tally:
        result = await ingest_youtube_batch.fn(
            [
                YouTubeRssSource(uri="feed://down"),
                YouTubeRssSource(uri="feed://ok"),
                *_videos(_IDS[1:]),
            ],
            _USER_ID,
        )

    assert [doc.source_uri for doc in result] == [
        _url(_IDS[0]),
        _url(_IDS[3]),
        _url(_IDS[4]),
    ]
    assert tally.count == 3


async def test_a_failed_collection_only_sends_its_own_chunk_to_gemini(
    world: _World,
) -> None:
    world.failing = {f"brightdata:{_IDS[2]}"}

    result = await ingest_youtube_batch.fn(_videos(_IDS), _USER_ID)

    assert world.gemini_requests == [[_url(_IDS[2]), _url(_IDS[3])]]
    assert len(result) == 5


@pytest.mark.parametrize("video_count", [0, 5])
async def test_invalid_inputs_are_stored_once_however_many_chunks_run(
    world: _World, video_count: int
) -> None:
    invalid = ["https://example.com/not-youtube", "not a url"]

    result = await ingest_youtube_batch.fn(
        [
            *_videos(_IDS[:video_count]),
            *(YouTubeVideoSource(uri=raw) for raw in invalid),
        ],
        _USER_ID,
    )

    assert [doc.source_uri for doc in world.stored if doc.ingest_error] == invalid
    assert len(result) == video_count


async def test_an_empty_shard_fetches_and_stores_nothing(world: _World) -> None:
    world.feeds = {"feed://a": []}

    result = await ingest_youtube_batch.fn([YouTubeRssSource(uri="feed://a")], _USER_ID)

    assert result == []
    assert world.events == []
