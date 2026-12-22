import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tree.data.web.web_scraper_api import BrightDataTimeoutError
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.data.youtube.brightdata_transcript_fetcher import BrightDataTranscriptFetcher
from tree.data.youtube.types import FetchedTranscript, VideoMetadata

_MODULE = "tree.data.youtube.brightdata_transcript_fetcher"
_SNAPSHOT = Path(__file__).parent / "fixtures" / "brightdata_youtube_snapshot.json"
_IDS = ["dQw4w9WgXcQ", "AAAaaaBBBcc", "CCCdddEEEff"]


def _url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _record(video_id: str = _IDS[0], **overrides: Any) -> dict[str, Any]:
    return {"url": _url(video_id), "transcript": f"text of {video_id}", **overrides}


@pytest.fixture
def collect(mocker: MockerFixture) -> AsyncMock:
    """The Bright Data collection; every submitted URL is billed."""

    return mocker.patch(f"{_MODULE}.collect", new_callable=AsyncMock, return_value=[])


@pytest.fixture
def fetcher() -> BrightDataTranscriptFetcher:
    return BrightDataTranscriptFetcher(
        api_key=SecretStr("key"), timeout_seconds=42.0, poll_interval_seconds=1.5
    )


async def _fetch_one(
    fetcher: BrightDataTranscriptFetcher, collect: AsyncMock, record: dict[str, Any]
) -> FetchedTranscript:
    collect.return_value = [record]
    [transcript] = await fetcher.fetch_many([_IDS[0]])
    assert transcript is not None
    return transcript


def test_a_missing_api_key_raises(mocker: MockerFixture) -> None:
    mocker.patch(
        f"{_MODULE}.settings", SimpleNamespace(brightdata_api_key=SecretStr(""))
    )

    with pytest.raises(BrightDataConfigurationError, match="BRIGHTDATA_API_KEY"):
        BrightDataTranscriptFetcher()


class TestCollection:
    async def test_bills_each_video_once_and_answers_in_input_order(
        self, fetcher: BrightDataTranscriptFetcher, collect: AsyncMock
    ) -> None:
        """Bright Data returns the records in any order, and may drop some."""

        collect.return_value = [
            {"input": {"url": _url(_IDS[1])}, "transcript": "matched by input"},
            _record(_IDS[0]),
        ]

        results = await fetcher.fetch_many(
            [
                _IDS[0],
                "not-a-youtube-url",
                f"https://youtu.be/{_IDS[1]}",
                _url(_IDS[0]),
                _IDS[2],
            ]
        )

        assert [r and r.plain_text for r in results] == [
            f"text of {_IDS[0]}",
            None,
            "matched by input",
            f"text of {_IDS[0]}",
            None,
        ]
        collect.assert_awaited_once()
        assert collect.await_args is not None
        assert collect.await_args.args[1] == [{"url": _url(i)} for i in _IDS]
        assert collect.await_args.kwargs == {
            "timeout_seconds": 42.0,
            "poll_interval_seconds": 1.5,
        }

    @pytest.mark.parametrize("inputs", [[], ["not-a-youtube-url", ""]])
    async def test_nothing_to_collect_is_not_billed(
        self,
        fetcher: BrightDataTranscriptFetcher,
        collect: AsyncMock,
        inputs: list[str],
    ) -> None:
        assert await fetcher.fetch_many(inputs) == [None] * len(inputs)

        collect.assert_not_awaited()

    @pytest.mark.parametrize(
        "error",
        [
            BrightDataConfigurationError("no key"),
            BrightDataRequestError("HTTP 429"),
            BrightDataTimeoutError("still running"),
        ],
    )
    async def test_a_failed_collection_is_not_read_as_missing_transcripts(
        self,
        fetcher: BrightDataTranscriptFetcher,
        collect: AsyncMock,
        error: Exception,
    ) -> None:
        collect.side_effect = error

        with pytest.raises(type(error)):
            await fetcher.fetch_many(_IDS)


class TestRecordMapping:
    async def test_maps_a_real_captured_record(
        self, fetcher: BrightDataTranscriptFetcher, collect: AsyncMock
    ) -> None:
        """``transcript_language`` lists the languages on offer, not the one used."""

        [record] = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))

        transcript = await _fetch_one(fetcher, collect, record)

        assert transcript.plain_text == record["transcript"]
        assert transcript.language is None
        assert transcript.metadata == VideoMetadata(
            video_id=_IDS[0],
            title=record["title"],
            channel="Rick Astley",
            channel_id="UCuAXFkgsw1L7xaCfnd5JJOw",
            publish_date=datetime(2009, 10, 25, 6, 57, 33, tzinfo=UTC),
            duration_seconds=213,
            description=record["description"],
        )
        assert len(transcript.segments) == len(record["formatted_transcript"])
        first = transcript.segments[0]
        assert (first.text, first.start_seconds, first.duration_seconds) == (
            "[♪♪♪]",
            1.36,
            1.68,
        )

    @pytest.mark.parametrize("transcript", [None, "", "   \n\t "])
    async def test_a_record_without_a_transcript_is_a_miss(
        self,
        fetcher: BrightDataTranscriptFetcher,
        collect: AsyncMock,
        transcript: str | None,
    ) -> None:
        collect.return_value = [_record(transcript=transcript)]

        assert await fetcher.fetch_many(_IDS[:1]) == [None]

    @pytest.mark.parametrize(
        ("date_posted", "expected"),
        [
            ("2009-10-25T06:57:33", datetime(2009, 10, 25, 6, 57, 33, tzinfo=UTC)),
            ("not-a-date", None),
            ("", None),
            (None, None),
        ],
    )
    async def test_publish_date_is_utc_or_unknown(
        self,
        fetcher: BrightDataTranscriptFetcher,
        collect: AsyncMock,
        date_posted: str | None,
        expected: datetime | None,
    ) -> None:
        transcript = await _fetch_one(
            fetcher, collect, _record(date_posted=date_posted)
        )

        assert transcript.metadata.publish_date == expected

    async def test_a_sparse_record_uses_what_it_has(
        self, fetcher: BrightDataTranscriptFetcher, collect: AsyncMock
    ) -> None:
        transcript = await _fetch_one(
            fetcher,
            collect,
            _record(
                handle_name=None,
                youtuber="@RickAstleyYT",
                formatted_transcript=None,
                transcription_language="English",
            ),
        )

        assert transcript.metadata.channel == "@RickAstleyYT"
        assert transcript.segments == []
        assert transcript.language == "English"
