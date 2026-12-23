"""The fallback **Transcript fetcher**, backed by Gemini video understanding."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from google import genai
from pydantic import BaseModel, SecretStr, ValidationError

from tree.config.settings import settings
from tree.data.youtube.types import (
    FetchedTranscript,
    TranscriptSegment,
    VideoMetadata,
)
from tree.data.youtube.youtube import canonical_video_url, extract_video_id
from tree.observability import track, update_current_span

logger = logging.getLogger(__name__)


_DEFAULT_MODEL = "gemini-helium"

_TRANSCRIPT_PROMPT = (
    "Return the verbatim spoken transcript of this YouTube video in English "
    "as the `transcript` field of a JSON object: one sentence per line, "
    "no timestamps, no commentary, no summary."
)


class _TranscriptResponse(BaseModel):
    """The structured output Gemini must return for one video.

    A guard against the model returning its working notes instead of the
    transcript (``thought / Let's see: / 00:01 "All right..."``). Measured
    live on a 19s clip, 2026-10-17 (Gemini 3.8 Flash): static processing 0/8
    leaked, agentic plain text 6/16, agentic with this schema 0/12. Static
    processing rarely leaks, so the schema is cheap insurance.
    """

    transcript: str


class GeminiTranscriptFetcher:
    """Fetches a transcript by sending the video URL to Gemini.

    Each call costs Gemini video tokens. Only ``VideoMetadata.video_id`` is filled in.
    An unresolvable input or a failed call gives ``None`` in its slot.
    """

    def __init__(
        self,
        *,
        api_key: SecretStr | None = None,
        model: str = _DEFAULT_MODEL,
        concurrency: int = 3,
    ) -> None:
        resolved_key = api_key if api_key is not None else settings.google_api_key
        secret_value = resolved_key.get_secret_value() if resolved_key else ""
        if not secret_value:
            raise RuntimeError("GOOGLE_API_KEY is not configured; see .env.example")

        self.model = model
        self.concurrency = concurrency
        self._semaphore = asyncio.Semaphore(concurrency)
        self._client = genai.Client(api_key=secret_value)

    async def fetch_many(
        self, video_urls_or_ids: list[str]
    ) -> list[FetchedTranscript | None]:
        if not video_urls_or_ids:
            return []

        async def _one(item: str) -> FetchedTranscript | None:
            async with self._semaphore:
                return await self._fetch_one(item)

        return await asyncio.gather(*(_one(item) for item in video_urls_or_ids))

    async def _fetch_one(self, url_or_id: str) -> FetchedTranscript | None:
        video_id = extract_video_id(url_or_id)
        if video_id is None:
            logger.debug("Could not resolve video id from input: %r", url_or_id)
            return None

        canonical_url = canonical_video_url(video_id)

        try:
            response = await self._call_gemini(canonical_url)
        except Exception as exc:
            logger.debug(
                "Gemini call failed for %s: %s", video_id, exc.__class__.__name__
            )
            return None

        text = self._extract_text(response)
        if not text or not text.strip():
            logger.debug("Gemini returned empty/whitespace for %s", video_id)
            return None

        return FetchedTranscript(
            metadata=VideoMetadata(video_id=video_id),
            segments=[
                TranscriptSegment(
                    text=text,
                    start_seconds=0.0,
                    duration_seconds=0.0,
                )
            ],
            language="en",
            plain_text=text,
        )

    @track(type="llm", name="gemini-video-transcript")
    async def _call_gemini(self, canonical_url: str) -> Any:
        """Ask Gemini for the transcript of one video.

        Processing is pinned to ``static`` because the default ``auto`` sends longer
        videos to agentic processing on ``google-genai`` 2.34.0 and later. For an
        18 min video on Hydrogen, agentic processing cost $0.26 to $0.34 and static
        processing cost $0.24. Static ``content_layers`` are not set because Gemini
        ignores them for YouTube URLs.

        Opik's genai integration does not trace ``interactions.create``, so this method
        opens its own span and records the token usage.
        """

        interaction = await self._client.aio.interactions.create(
            model=self.model,
            input=[
                {"type": "video", "uri": canonical_url, "processing": "static"},
                {"type": "text", "text": _TRANSCRIPT_PROMPT},
            ],
            response_mime_type="application/json",
            response_format=_TranscriptResponse.model_json_schema(),
            store=False,
        )
        _record_interaction_usage(interaction)
        return interaction

    @staticmethod
    def _extract_text(response: Any) -> str | None:
        """Return the transcript, or ``None`` when the interaction did not complete or
        its output is malformed.
        """

        try:
            status = getattr(response, "status", None)
            if status != "completed":
                logger.debug(
                    "Gemini interaction ended with status %r: %s",
                    status,
                    getattr(response, "errors", None),
                )
                return None
            text = getattr(response, "output_text", None)
        except Exception as exc:
            logger.debug(
                "Gemini response refused text extraction: %s",
                exc.__class__.__name__,
            )
            return None
        if text is None:
            return None
        try:
            return _TranscriptResponse.model_validate_json(text).transcript
        except ValidationError as exc:
            logger.debug(
                "Gemini returned a malformed transcript object: %s",
                exc.error_count(),
            )
            return None


def _record_interaction_usage(interaction: Any) -> None:
    """Record the token usage on the current Opik span.

    Tool-use tokens count as prompt tokens, and thought tokens count as completion
    tokens. An error is only logged, because telemetry must never break the call.
    """

    try:
        usage = interaction.usage
        if usage is None:
            return
        update_current_span(
            provider="google_ai",
            model=interaction.model,
            usage={
                "prompt_tokens": (usage.total_input_tokens or 0)
                + (usage.total_tool_use_tokens or 0),
                "completion_tokens": (usage.total_output_tokens or 0)
                + (usage.total_thought_tokens or 0),
                "total_tokens": usage.total_tokens or 0,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik Gemini usage recording no-op: %s", exc)
