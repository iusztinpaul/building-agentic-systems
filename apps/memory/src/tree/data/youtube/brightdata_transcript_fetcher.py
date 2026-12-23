"""The primary **Transcript fetcher**, backed by Bright Data's YouTube dataset."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from pydantic import SecretStr

from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.data.web.web_scraper_api import collect
from tree.data.web.web_unlocker import BrightDataConfigurationError
from tree.data.youtube.types import (
    FetchedTranscript,
    TranscriptSegment,
    VideoMetadata,
)
from tree.data.youtube.youtube import canonical_video_url, extract_video_id

logger = logging.getLogger(__name__)


_YOUTUBE_DATASET_ID = "gd_lk56epmy2i5g7lzu0k"

_MILLISECONDS_PER_SECOND = 1000.0


class BrightDataTranscriptFetcher:
    """Fetches caption transcripts and video metadata through Bright Data.

    It costs about $0.70 per 1,000 records, which is far cheaper than Gemini video
    tokens.
    """

    def __init__(
        self,
        *,
        api_key: SecretStr | None = None,
        timeout_seconds: float | None = None,
        poll_interval_seconds: float | None = None,
    ) -> None:
        """Resolve the timing settings and require a Bright Data API key.

        ``api_key`` is only checked here. ``collect`` reads the key from the settings.
        """

        resolved_key = api_key if api_key is not None else settings.brightdata_api_key
        if not (resolved_key and resolved_key.get_secret_value()):
            raise BrightDataConfigurationError(
                "BRIGHTDATA_API_KEY is not set; see .env.example"
            )

        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else app_config.youtube.brightdata_timeout_seconds
        )
        self.poll_interval_seconds = (
            poll_interval_seconds
            if poll_interval_seconds is not None
            else app_config.youtube.brightdata_poll_interval_seconds
        )

    async def fetch_many(
        self, video_urls_or_ids: list[str]
    ) -> list[FetchedTranscript | None]:
        """Fetch all transcripts in one collection, aligned with the input order.

        A video without a transcript gives ``None`` in its slot. Bright Data bills
        repeated and invalid inputs, so neither is submitted.

        Raises:
            BrightDataConfigurationError, BrightDataRequestError,
            BrightDataTimeoutError: If the whole collection fails. The caller then falls
                back to Gemini for the whole batch.
        """

        if not video_urls_or_ids:
            return []

        slot_ids = [self._resolve(item) for item in video_urls_or_ids]

        collectable_ids = list(dict.fromkeys(i for i in slot_ids if i is not None))
        if not collectable_ids:
            return [None] * len(slot_ids)

        records = await collect(
            _YOUTUBE_DATASET_ID,
            [{"url": canonical_video_url(video_id)} for video_id in collectable_ids],
            timeout_seconds=self.timeout_seconds,
            poll_interval_seconds=self.poll_interval_seconds,
        )
        records_by_id = self._index_by_video_id(records)

        return [
            self._to_transcript(records_by_id.get(slot_id), slot_id)
            if slot_id is not None
            else None
            for slot_id in slot_ids
        ]

    @staticmethod
    def _resolve(url_or_id: str) -> str | None:
        video_id = extract_video_id(url_or_id)
        if video_id is None:
            logger.debug("Could not resolve video id from input: %r", url_or_id)
        return video_id

    @staticmethod
    def _index_by_video_id(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Key records by video id, because Bright Data returns them in arbitrary order."""

        indexed: dict[str, dict[str, Any]] = {}
        for record in records:
            source_url = record.get("url") or (record.get("input") or {}).get("url")
            video_id = extract_video_id(source_url) if source_url else None
            if video_id is not None:
                indexed.setdefault(video_id, record)
        return indexed

    @classmethod
    def _to_transcript(
        cls, record: dict[str, Any] | None, video_id: str
    ) -> FetchedTranscript | None:
        """Map one record to a transcript, or ``None`` when it has no transcript.

        The language comes from ``transcription_language``. The similar
        ``transcript_language`` field lists the languages that YouTube offers.
        """

        if record is None:
            logger.debug("Bright Data returned no record for %s", video_id)
            return None

        plain_text = record.get("transcript")
        if not isinstance(plain_text, str) or not plain_text.strip():
            logger.debug("Bright Data record for %s has no transcript", video_id)
            return None

        return FetchedTranscript(
            metadata=cls._to_metadata(record, video_id),
            segments=cls._to_segments(record.get("formatted_transcript")),
            language=cls._non_empty_str(record.get("transcription_language")),
            plain_text=plain_text,
        )

    @classmethod
    def _to_metadata(cls, record: dict[str, Any], video_id: str) -> VideoMetadata:
        """Map the metadata fields of one record.

        ``handle_name`` is the display name, which matches the channel name from oEmbed
        and the feeds. ``youtuber`` is the ``@handle``.
        """

        return VideoMetadata(
            video_id=cls._non_empty_str(record.get("video_id")) or video_id,
            title=cls._non_empty_str(record.get("title")),
            channel=cls._non_empty_str(record.get("handle_name"))
            or cls._non_empty_str(record.get("youtuber")),
            channel_id=cls._non_empty_str(record.get("youtuber_id")),
            publish_date=cls._to_utc_datetime(record.get("date_posted")),
            duration_seconds=cls._to_int(record.get("video_length")),
            description=cls._non_empty_str(record.get("description")),
        )

    @classmethod
    def _to_segments(cls, raw_segments: Any) -> list[TranscriptSegment]:
        if not isinstance(raw_segments, list):
            return []

        return [
            TranscriptSegment(
                text=entry["text"],
                start_seconds=cls._ms_to_seconds(entry.get("start_time")),
                duration_seconds=cls._ms_to_seconds(entry.get("duration")),
            )
            for entry in raw_segments
            if isinstance(entry, dict) and isinstance(entry.get("text"), str)
        ]

    @staticmethod
    def _ms_to_seconds(value: Any) -> float:
        """Convert milliseconds to seconds. A missing or non-numeric value becomes 0.0."""

        if isinstance(value, bool) or not isinstance(value, int | float):
            return 0.0
        return value / _MILLISECONDS_PER_SECOND

    @staticmethod
    def _non_empty_str(value: Any) -> str | None:
        if isinstance(value, str) and value.strip():
            return value
        return None

    @staticmethod
    def _to_int(value: Any) -> int | None:
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return int(value)

    @staticmethod
    def _to_utc_datetime(value: Any) -> datetime | None:
        """Parse an ISO-8601 timestamp to UTC. A naive timestamp is read as UTC."""

        if not isinstance(value, str) or not value.strip():
            return None

        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            logger.debug("Unparseable date_posted: %r", value)
            return None

        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
