"""Single-video YouTube flow, and the transcript, build and load steps that it
shares with the batch flow.
"""

from __future__ import annotations

import logging

from beanie import PydanticObjectId
from prefect import flow, task
from pydantic import SecretStr

from tree.config.settings import settings
from tree.data.batch import gather_isolated
from tree.data.web.web_scraper_api import BrightDataTimeoutError
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.data.youtube.brightdata_transcript_fetcher import BrightDataTranscriptFetcher
from tree.data.youtube.gemini_transcript_fetcher import GeminiTranscriptFetcher
from tree.data.youtube.types import (
    FetchedTranscript,
    VideoMetadata,
    merge_video_metadata,
)
from tree.data.youtube.youtube import (
    INVALID_URL_ERROR,
    build_document,
    build_failure_document,
    canonical_video_url,
    extract_video_id,
    fetch_oembed_metadata,
    load_video_document,
    parse_oembed_metadata,
)
from tree.entities.documents import Document

logger = logging.getLogger(__name__)


_TranscribedItem = tuple[str, VideoMetadata, FetchedTranscript]

_FailedItem = tuple[str, VideoMetadata | None, str]

_REASON_NO_BRIGHTDATA_TRANSCRIPT = "no_brightdata_transcript"
_REASON_BRIGHTDATA_NOT_CONFIGURED = "brightdata_not_configured"
_REASON_BRIGHTDATA_REQUEST_ERROR = "brightdata_request_error"
_REASON_BRIGHTDATA_TIMEOUT = "brightdata_timeout"

_STATE_EMPTY = "returned empty"
_STATE_NOT_CONFIGURED = "not configured"
_STATE_FETCH_FAILED = "unavailable (fetch failed)"

_BRIGHTDATA_STATES = {
    _REASON_NO_BRIGHTDATA_TRANSCRIPT: _STATE_EMPTY,
    _REASON_BRIGHTDATA_NOT_CONFIGURED: _STATE_NOT_CONFIGURED,
    _REASON_BRIGHTDATA_REQUEST_ERROR: "unavailable (trigger rejected)",
    _REASON_BRIGHTDATA_TIMEOUT: "unavailable (poll timeout)",
}


@task(
    name="fetch-youtube-transcripts-batch",
    retries=2,
    retry_delay_seconds=5,
)
async def fetch_transcripts_batch(
    items: list[tuple[str, VideoMetadata]],
) -> tuple[list[_TranscribedItem], list[_FailedItem]]:
    """Run the **Transcript fallback chain** over one batch.

    Returns the transcribed videos, and the failed videos with the error to persist.

    The fetchers are built inside the task because a Prefect task input must be
    picklable, and their clients are not.
    """

    if not items:
        return [], []

    brightdata_configured = _is_configured(settings.brightdata_api_key)
    gemini_configured = _is_configured(settings.google_api_key)
    if not brightdata_configured and not gemini_configured:
        raise RuntimeError(
            "Neither BRIGHTDATA_API_KEY nor GOOGLE_API_KEY is configured; "
            "see .env.example"
        )

    video_urls = [url for url, _ in items]
    transcripts, brightdata_reason = await _fetch_primary(
        video_urls, configured=brightdata_configured
    )

    gemini_state = _STATE_EMPTY if gemini_configured else _STATE_NOT_CONFIGURED
    missing = [index for index, slot in enumerate(transcripts) if slot is None]
    if missing:
        reason = brightdata_reason or _REASON_NO_BRIGHTDATA_TRANSCRIPT
        if gemini_configured:
            logger.warning(
                "Falling back to Gemini for %d/%d videos (reason=%s) — consumes "
                "Gemini tokens and incurs API cost",
                len(missing),
                len(video_urls),
                reason,
            )
            fallback, gemini_answered = await _fetch_fallback(
                [video_urls[index] for index in missing],
                batch_size=len(video_urls),
            )
            for index, transcript in zip(missing, fallback, strict=True):
                transcripts[index] = transcript
            if not gemini_answered:
                gemini_state = _STATE_FETCH_FAILED
        else:
            logger.warning(
                "No Gemini fallback for %d/%d videos (reason=%s): GOOGLE_API_KEY is "
                "not configured — recording ingest_error rows",
                len(missing),
                len(video_urls),
                reason,
            )

    error = _no_transcript_error(
        brightdata_state=_BRIGHTDATA_STATES[
            brightdata_reason or _REASON_NO_BRIGHTDATA_TRANSCRIPT
        ],
        gemini_state=gemini_state,
    )

    transcribed: list[_TranscribedItem] = []
    failed: list[_FailedItem] = []
    for (url, metadata), transcript in zip(items, transcripts, strict=True):
        if transcript is None:
            logger.warning("No transcript for %s (%s)", url, error)
            failed.append((url, metadata, error))
        else:
            transcribed.append((url, metadata, transcript))
    return transcribed, failed


def _is_configured(api_key: SecretStr | None) -> bool:
    return bool(api_key and api_key.get_secret_value())


async def _fetch_primary(
    video_urls: list[str], *, configured: bool
) -> tuple[list[FetchedTranscript | None], str | None]:
    """Run Bright Data over the batch.

    A failed collection returns empty slots and the reason, so that the batch falls
    back to Gemini. The reason is ``None`` when the collection answered.
    """

    if not configured:
        return [None] * len(video_urls), _REASON_BRIGHTDATA_NOT_CONFIGURED

    try:
        transcripts = await BrightDataTranscriptFetcher().fetch_many(video_urls)
    except BrightDataConfigurationError as exc:
        return _brightdata_unavailable(
            video_urls, _REASON_BRIGHTDATA_NOT_CONFIGURED, exc
        )
    except BrightDataTimeoutError as exc:
        return _brightdata_unavailable(video_urls, _REASON_BRIGHTDATA_TIMEOUT, exc)
    except BrightDataRequestError as exc:
        return _brightdata_unavailable(
            video_urls, _REASON_BRIGHTDATA_REQUEST_ERROR, exc
        )

    return list(transcripts), None


async def _fetch_fallback(
    video_urls: list[str], *, batch_size: int
) -> tuple[list[FetchedTranscript | None], bool]:
    """Run Gemini over the videos without a transcript, and report whether it answered.

    A Gemini failure returns empty slots. If it escaped, Prefect would retry the task
    and pay again for the Bright Data collection.
    """

    try:
        transcripts = await GeminiTranscriptFetcher().fetch_many(video_urls)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Gemini fallback failed for %d/%d videos (%s: %s) — keeping the "
            "Bright Data transcripts already fetched and recording ingest_error "
            "rows for the rest",
            len(video_urls),
            batch_size,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        return [None] * len(video_urls), False

    return list(transcripts), True


def _brightdata_unavailable(
    video_urls: list[str], reason: str, exc: Exception
) -> tuple[list[FetchedTranscript | None], str]:
    logger.warning(
        "Bright Data collection unavailable for %d videos (reason=%s): %s",
        len(video_urls),
        reason,
        exc,
    )
    return [None] * len(video_urls), reason


def _no_transcript_error(*, brightdata_state: str, gemini_state: str) -> str:
    if brightdata_state == _STATE_EMPTY and gemini_state == _STATE_EMPTY:
        return "no_transcript: brightdata + gemini both returned empty"
    return f"no_transcript: brightdata {brightdata_state}; gemini {gemini_state}"


async def build_batch(
    transcribed: list[_TranscribedItem],
    failed: list[_FailedItem],
    user_id: PydanticObjectId,
) -> list[Document]:
    """Build a ``Document`` for each transcribed video and a failure row for each
    failed one.
    """

    documents: list[Document] = []
    for url, metadata, transcript in transcribed:
        video_id = extract_video_id(url)
        if video_id is None:  # pragma: no cover
            continue
        documents.append(
            build_document(
                video_id=video_id,
                metadata=merge_video_metadata(metadata, transcript.metadata),
                transcript=transcript,
                user_id=user_id,
            )
        )

    documents.extend(
        build_failure_document(
            source_uri=source_uri,
            metadata=metadata,
            ingest_error=ingest_error,
            user_id=user_id,
        )
        for source_uri, metadata, ingest_error in failed
    )
    return documents


@task(name="load-youtube-batch", retries=3, retry_delay_seconds=5)
async def load_batch(docs: list[Document]) -> list[Document]:
    """Persist each document of one batch, and return the ones that were written.

    A retry never inserts twice because the load skips known videos.
    """

    ingested, failures = await gather_isolated(docs, load_video_document)
    if failures:
        logger.warning("load_batch: %d/%d videos failed", failures, len(docs))
    return ingested


async def _batch_build_and_load(
    items: list[tuple[str, VideoMetadata]],
    user_id: PydanticObjectId,
    *,
    invalid_inputs: list[str] | None = None,
) -> list[Document]:
    """Fetch transcripts, build the documents, and persist them.

    ``invalid_inputs`` are raw strings without a video id. They become failure rows
    and never reach a transcript backend. Failure rows are persisted but not
    returned.
    """

    transcribed, failed = await fetch_transcripts_batch(items)
    failed = [
        *failed,
        *((raw_input, None, INVALID_URL_ERROR) for raw_input in invalid_inputs or []),
    ]
    documents = await build_batch(transcribed, failed, user_id)
    loaded = await load_batch(documents)
    return [doc for doc in loaded if doc.ingest_error is None]


async def _resolve_video_item(
    video_url: str,
) -> tuple[str, VideoMetadata] | None:
    """Return the canonical URL and the oEmbed metadata of a video, or ``None`` when
    the input has no video id.
    """

    video_id = extract_video_id(video_url)
    if video_id is None:
        logger.warning("Could not resolve video id from input: %s", video_url)
        return None

    canonical_url = canonical_video_url(video_id)
    payload = await fetch_oembed_metadata(canonical_url)
    metadata = parse_oembed_metadata(payload, video_id=video_id)
    return canonical_url, metadata


@task(name="resolve-youtube-video", retries=3, retry_delay_seconds=5)
async def resolve_video(video_url: str) -> tuple[str, VideoMetadata] | None:
    """Resolve one video in its own task, so that a failed oEmbed request is retried.

    The single-video flow has no retries of its own.
    """

    return await _resolve_video_item(video_url)


def _partition_video_inputs(video_urls: list[str]) -> tuple[list[str], list[str]]:
    """Split inputs into resolvable URLs and raw strings without a video id.

    The batch flow persists the second group as failure rows.
    """

    resolvable: list[str] = []
    invalid: list[str] = []
    for video_url in video_urls:
        if extract_video_id(video_url) is None:
            logger.warning("Could not resolve video id from input: %s", video_url)
            invalid.append(video_url)
        else:
            resolvable.append(video_url)
    return resolvable, invalid


async def _ingest_youtube_video_one(
    video_url: str,
    user_id: PydanticObjectId,
) -> Document | None:
    """Ingest one video. An input without a video id is persisted as a failure row.

    Returns ``None`` when nothing new was ingested.
    """

    resolved = await resolve_video(video_url)
    if resolved is None:
        await _batch_build_and_load([], user_id, invalid_inputs=[video_url])
        return None

    ingested = await _batch_build_and_load([resolved], user_id)
    return ingested[0] if ingested else None


@flow(name="ingest-youtube-video-etl", log_prints=True, validate_parameters=False)
async def ingest_youtube_video(
    video_url: str,
    user_id: PydanticObjectId,
) -> Document | None:
    """Ingest one video in its own flow run, for the MCP ``ingest_url`` router.

    The flow has no ``retries`` because its tasks already retry. A flow retry would
    also pay again for the Bright Data collection.
    """

    return await _ingest_youtube_video_one(video_url, user_id)
