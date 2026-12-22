import asyncio
from functools import partial
from unittest.mock import MagicMock

import httpx
import pytest
from beanie import PydanticObjectId
from pydantic import SecretStr
from pytest_mock import MockerFixture

import tree.data.youtube.youtube_pipeline as youtube_pipeline
from tree.config.settings import settings
from tree.data.web.web_scraper_api import BrightDataTimeoutError
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.data.youtube.types import FetchedTranscript, VideoMetadata
from tree.data.youtube.youtube_pipeline import (
    _batch_build_and_load,
    fetch_transcripts_batch,
)
from tree.entities.documents import Document

_IDS = ["eYaWxljC4sA", "AAAaaaBBBcc", "ZZZzzzYYYxx"]
_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


def _url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


_URLS = [_url(video_id) for video_id in _IDS]
_ITEMS = [
    (_url(video_id), VideoMetadata(video_id=video_id, title="Base", channel="Base"))
    for video_id in _IDS
]


class _Backend:
    """A transcript backend that knows ``titles`` by video id, or is down.

    Constructing it without its API key raises, as the real ones do.
    """

    def __init__(self, mocker: MockerFixture, name: str, key_name: str) -> None:
        self.titles: dict[str, str | None] = {}
        self.error: BaseException | None = None
        self.requests: list[list[str]] = []
        self._mocker = mocker
        self._key_name = key_name
        self.configure("key")
        self.constructor = mocker.patch.object(
            youtube_pipeline, name, side_effect=self._construct
        )

    def configure(self, api_key: str) -> None:
        self._mocker.patch.object(settings, self._key_name, SecretStr(api_key))

    def _construct(self) -> MagicMock:
        if not getattr(settings, self._key_name).get_secret_value():
            raise RuntimeError(f"{self._key_name} is not set")
        return MagicMock(fetch_many=self._fetch_many)

    async def _fetch_many(self, urls: list[str]) -> list[FetchedTranscript | None]:
        self.requests.append(urls)
        if self.error is not None:
            raise self.error
        return [
            FetchedTranscript(
                metadata=VideoMetadata(
                    video_id=url[-11:], title=self.titles[url[-11:]]
                ),
                segments=[],
                plain_text="spoken words",
            )
            if url[-11:] in self.titles
            else None
            for url in urls
        ]


@pytest.fixture
def brightdata(mocker: MockerFixture) -> _Backend:
    return _Backend(mocker, "BrightDataTranscriptFetcher", "brightdata_api_key")


@pytest.fixture
def gemini(mocker: MockerFixture) -> _Backend:
    return _Backend(mocker, "GeminiTranscriptFetcher", "google_api_key")


class TestFallbackChain:
    async def test_gemini_is_not_billed_when_bright_data_has_everything(
        self, brightdata: _Backend, gemini: _Backend
    ) -> None:
        brightdata.titles = dict.fromkeys(_IDS)

        transcribed, failed = await fetch_transcripts_batch.fn(_ITEMS)

        assert [url for url, _, _ in transcribed] == _URLS
        assert failed == []
        assert brightdata.requests == [_URLS]
        assert gemini.requests == []

    async def test_gemini_only_gets_the_videos_bright_data_missed(
        self, brightdata: _Backend, gemini: _Backend
    ) -> None:
        brightdata.titles = {_IDS[0]: "Bright Data"}
        gemini.titles = {_IDS[1]: "Gemini"}

        transcribed, failed = await fetch_transcripts_batch.fn(_ITEMS)

        assert gemini.requests == [_URLS[1:]]
        assert [(url, t.metadata.title) for url, _, t in transcribed] == [
            (_URLS[0], "Bright Data"),
            (_URLS[1], "Gemini"),
        ]
        assert [(url, metadata) for url, metadata, _ in failed] == [_ITEMS[2]]

    @pytest.mark.parametrize(
        "error",
        [
            BrightDataConfigurationError("no key"),
            BrightDataRequestError("trigger rejected"),
            BrightDataTimeoutError("still running"),
        ],
    )
    async def test_a_failed_collection_sends_the_whole_batch_to_gemini(
        self, brightdata: _Backend, gemini: _Backend, error: Exception
    ) -> None:
        brightdata.error = error
        gemini.titles = dict.fromkeys(_IDS)

        transcribed, failed = await fetch_transcripts_batch.fn(_ITEMS)

        assert gemini.requests == [_URLS]
        assert len(transcribed) == 3
        assert failed == []

    async def test_an_unreachable_bright_data_sends_the_whole_batch_to_gemini(
        self, mocker: MockerFixture, gemini: _Backend
    ) -> None:
        """Runs the real fetcher and client, whose job is to type the outage."""

        def _refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("unreachable")

        mocker.patch.object(settings, "brightdata_api_key", SecretStr("key"))
        mocker.patch(
            "tree.data.web.web_scraper_api.httpx.AsyncClient",
            partial(httpx.AsyncClient, transport=httpx.MockTransport(_refuse)),
        )
        gemini.titles = dict.fromkeys(_IDS)

        transcribed, _ = await fetch_transcripts_batch.fn(_ITEMS)

        assert gemini.requests == [_URLS]
        assert len(transcribed) == 3

    async def test_a_gemini_outage_keeps_the_transcripts_already_paid_for(
        self, brightdata: _Backend, gemini: _Backend
    ) -> None:
        """Raising would make the task retry re-bill the Bright Data collection."""

        brightdata.titles = {_IDS[0]: None}
        gemini.error = RuntimeError("gemini 500")

        transcribed, failed = await fetch_transcripts_batch.fn(_ITEMS)

        assert [url for url, _, _ in transcribed] == _URLS[:1]
        assert [url for url, _, _ in failed] == _URLS[1:]

    async def test_a_cancelled_run_is_not_recorded_as_a_gemini_outage(
        self, brightdata: _Backend, gemini: _Backend
    ) -> None:
        gemini.error = asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await fetch_transcripts_batch.fn(_ITEMS)

    async def test_no_backend_configured_raises(
        self, brightdata: _Backend, gemini: _Backend
    ) -> None:
        brightdata.configure("")
        gemini.configure("")

        with pytest.raises(RuntimeError, match="BRIGHTDATA_API_KEY.*GOOGLE_API_KEY"):
            await fetch_transcripts_batch.fn(_ITEMS)

    async def test_an_empty_batch_builds_no_backend(
        self, brightdata: _Backend, gemini: _Backend
    ) -> None:
        assert await fetch_transcripts_batch.fn([]) == ([], [])

        brightdata.constructor.assert_not_called()
        gemini.constructor.assert_not_called()

    @pytest.mark.parametrize(
        ("brightdata_key", "brightdata_error", "gemini_key", "gemini_error", "error"),
        [
            ("key", None, "key", None, "brightdata + gemini both returned empty"),
            ("key", None, "", None, "brightdata returned empty; gemini not configured"),
            ("", None, "key", None, "brightdata not configured; gemini returned empty"),
            (
                "key",
                BrightDataTimeoutError("secret detail"),
                "key",
                RuntimeError("secret detail"),
                "brightdata unavailable (poll timeout); "
                "gemini unavailable (fetch failed)",
            ),
            (
                "key",
                BrightDataRequestError("secret detail"),
                "key",
                None,
                "brightdata unavailable (trigger rejected); gemini returned empty",
            ),
        ],
        ids=[
            "both-empty",
            "no-gemini-key",
            "no-brightdata-key",
            "both-down",
            "bd-down",
        ],
    )
    async def test_the_stored_error_names_what_each_backend_did(
        self,
        brightdata: _Backend,
        gemini: _Backend,
        brightdata_key: str,
        brightdata_error: Exception | None,
        gemini_key: str,
        gemini_error: Exception | None,
        error: str,
    ) -> None:
        brightdata.configure(brightdata_key)
        brightdata.error = brightdata_error
        gemini.configure(gemini_key)
        gemini.error = gemini_error

        _, failed = await fetch_transcripts_batch.fn(_ITEMS[:1])

        assert [stored for _, _, stored in failed] == [f"no_transcript: {error}"]


class TestBuildAndLoad:
    @pytest.fixture
    def stored(self, mocker: MockerFixture) -> list[Document]:
        """Every Document written; the load of ``_IDS[2]`` fails."""

        documents: list[Document] = []

        async def _load(doc: Document) -> Document:
            if doc.source_uri == _URLS[2]:
                raise RuntimeError("load failed")
            documents.append(doc)
            return doc

        mocker.patch.object(youtube_pipeline, "load_video_document", _load)
        return documents

    async def test_failures_are_stored_but_only_ingests_are_returned(
        self, brightdata: _Backend, gemini: _Backend, stored: list[Document]
    ) -> None:
        brightdata.titles = {_IDS[0]: "Bright Data", _IDS[2]: None}

        result = await _batch_build_and_load(
            _ITEMS, _USER_ID, invalid_inputs=["not a url"]
        )

        assert [doc.source_uri for doc in result] == [_URLS[0]]
        assert [
            (doc.source_uri, doc.content, (doc.ingest_error or "").split(":")[0])
            for doc in stored
        ] == [
            (_URLS[0], "spoken words", ""),
            (_URLS[1], None, "no_transcript"),
            ("not a url", None, "invalid_url"),
        ]
        assert {doc.user_id for doc in stored} == {_USER_ID}

    async def test_the_transcript_metadata_wins_where_it_is_known(
        self, brightdata: _Backend, stored: list[Document]
    ) -> None:
        brightdata.titles = {_IDS[0]: "Bright Data", _IDS[1]: None}

        result = await _batch_build_and_load(_ITEMS[:2], _USER_ID)

        assert [(doc.title, doc.authors) for doc in result] == [
            ("Bright Data", ["Base"]),
            ("Base", ["Base"]),
        ]
