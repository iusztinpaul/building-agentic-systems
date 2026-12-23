"""Data types shared by the YouTube modules."""

from datetime import datetime

from pydantic import BaseModel, field_validator


class VideoMetadata(BaseModel):
    """Metadata of one YouTube video.

    ``video_id`` is the bare 11-character identifier, never a URL.
    """

    video_id: str
    title: str | None = None
    channel: str | None = None
    channel_id: str | None = None
    publish_date: datetime | None = None
    duration_seconds: int | None = None
    description: str | None = None

    @field_validator("publish_date")
    @classmethod
    def _publish_date_must_be_tz_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("publish_date must be timezone-aware (UTC)")
        return value


def merge_video_metadata(base: VideoMetadata, override: VideoMetadata) -> VideoMetadata:
    """Return a copy of ``base`` where every non-``None`` field of ``override`` wins."""

    return base.model_copy(
        update={
            field: value
            for field, value in override.model_dump().items()
            if value is not None
        }
    )


class TranscriptSegment(BaseModel):
    text: str
    start_seconds: float
    duration_seconds: float


class FetchedTranscript(BaseModel):
    """The transcript of one video.

    ``segments`` can be empty. ``plain_text`` is the text that gets ingested.
    """

    metadata: VideoMetadata
    segments: list[TranscriptSegment]
    language: str | None = None
    plain_text: str
