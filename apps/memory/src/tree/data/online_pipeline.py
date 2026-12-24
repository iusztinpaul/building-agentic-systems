"""Routing of one realtime source to the leaf pipeline that ingests it."""

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal, Union
from urllib.parse import urlparse

from beanie import PydanticObjectId
from prefect import tags
from pydantic import AwareDatetime, BaseModel, Field

from tree.config.sources import (
    SubstackArticleSource,
    SubstackRssSource,
)
from tree.config.sources import default_configured_sources
from tree.data.conversation.conversation import conversation_source_uri
from tree.data.file.file import file_source_uri
from tree.data.youtube.youtube import canonical_video_url, extract_video_id
from tree.entities.documents import Document, clean_source_uri
from tree.config.constants import TAGS_DATA_ONLINE
from tree.observability import (
    configure_opik,
    pipeline_metadata,
    span,
)

logger = logging.getLogger(__name__)

_ONLINE_METADATA = pipeline_metadata("data")


_SUPPORTED_SCHEMES: frozenset[str] = frozenset({"http", "https"})


async def _ingest_substack_article(
    url: str, user_id: PydanticObjectId
) -> Document | None:
    from tree.data.substack.substack_pipeline import (
        ingest_substack_article,
    )

    return await ingest_substack_article(url, user_id)


async def _ingest_youtube_video(url: str, user_id: PydanticObjectId) -> Document | None:
    from tree.data.youtube.youtube_pipeline import ingest_youtube_video

    return await ingest_youtube_video(url, user_id)


async def _ingest_web_url(url: str, user_id: PydanticObjectId) -> Document | None:
    from tree.data.web.web_pipeline import ingest_web_url

    return await ingest_web_url(url, user_id)


_URL_HANDLERS: list[
    tuple[str, Callable[[str, PydanticObjectId], Awaitable[Document | None]]]
] = [
    ("youtube.com", _ingest_youtube_video),
    ("youtu.be", _ingest_youtube_video),
    ("substack.com", _ingest_substack_article),
]


_YOUTUBE_URL_PATTERNS: list[str] = [
    pattern for pattern, handler in _URL_HANDLERS if handler is _ingest_youtube_video
]


def _is_on_domain(url: str, domain: str) -> bool:
    host = urlparse(url).hostname or ""
    return host == domain or host.endswith(f".{domain}")


@functools.cache
def _get_configured_substack_domains() -> set[str]:
    """Return the hosts of the configured Substack sources.

    The URL of a publication on a custom domain does not show that it is a
    Substack.
    """

    domains: set[str] = set()
    for entry in default_configured_sources():
        if not isinstance(entry, (SubstackRssSource, SubstackArticleSource)):
            continue
        parsed = urlparse(entry.uri)
        if parsed.netloc:
            domains.add(parsed.netloc.lower().removeprefix("www."))
    return domains


def validate_url(url: str) -> None:
    """Raise ``ValueError`` when online ingestion cannot handle ``url``.

    Callers run this before they submit a deployment run, so that a bad URL
    fails at once and not inside a remote flow run. A YouTube channel feed is
    rejected because it yields many documents and online ingestion stores one.
    """

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"Unsupported URL scheme '{scheme}': only http and https are accepted "
            f"(got {url!r})."
        )

    if not parsed.netloc:
        raise ValueError(f"URL is missing a host: {url!r}")

    bare_domain = parsed.netloc.lower().removeprefix("www.")

    if bare_domain in {"youtube.com", "m.youtube.com"} and (
        parsed.path == "/feeds/videos.xml"
    ):
        raise ValueError(
            "RSS feed URLs are not supported by ingest_url; configure them as "
            "'youtube_rss' in app config."
        )


async def _ingest_url(url: str, user_id: PydanticObjectId) -> Document | None:
    validate_url(url)
    domain = urlparse(url).netloc.lower()

    for pattern, handler in _URL_HANDLERS:
        if _is_on_domain(url, pattern):
            logger.info("Routing URL to '%s' pipeline: %s", pattern, url)
            return await handler(url, user_id)

    bare_domain = domain.removeprefix("www.")
    if bare_domain in _get_configured_substack_domains():
        logger.info("Routing URL to 'substack (custom domain)' pipeline: %s", url)
        return await _ingest_substack_article(url, user_id)

    logger.info("Routing URL to 'web (Bright Data fallback)' pipeline: %s", url)
    return await _ingest_web_url(url, user_id)


class UrlSource(BaseModel):
    type: Literal["url"] = "url"
    uri: str = Field(min_length=1)


class FileSource(BaseModel):
    """A file that the caller already read.

    ``path`` only identifies the document and gives its default title. The
    pipeline never opens it.
    """

    type: Literal["file"] = "file"
    path: str = Field(min_length=1)
    content: str = Field(min_length=1)
    title: str | None = None


class ConversationSource(BaseModel):
    """A conversation, which replaces the stored version of its ``session_uri``.

    The replace deletes the stored version before the leaf pipeline runs, so an
    input that the leaf would reject must fail here.
    """

    type: Literal["conversation"] = "conversation"
    text: str = Field(pattern=r"\S")
    title: str | None = None
    session_uri: str | None = None
    session_started_at: AwareDatetime | None = None


OnlineSource = Annotated[
    Union[UrlSource, FileSource, ConversationSource],
    Field(discriminator="type"),
]


async def _ingest_file(
    source: FileSource, user_id: PydanticObjectId
) -> Document | None:
    from tree.data.file.file_pipeline import ingest_file

    return await ingest_file(source.path, source.content, user_id, source.title)


async def _ingest_conversation(
    source: ConversationSource, user_id: PydanticObjectId
) -> Document | None:
    from tree.data.conversation.conversation_pipeline import ingest_conversation

    return await ingest_conversation(
        source.text,
        user_id,
        title=source.title,
        session_uri=source.session_uri,
        session_started_at=source.session_started_at,
    )


def source_uri_for(source: OnlineSource) -> str:
    """Return the ``source_uri`` that the leaf pipeline stores for ``source``.

    The dispatcher looks up duplicates by this key before it submits a run. Each
    branch calls the same helper as the leaf, so that the lookup and the insert
    never use different keys. ``_YOUTUBE_URL_PATTERNS`` comes from the
    **URL router** registry for the same reason.
    """

    match source:
        case UrlSource():
            if any(_is_on_domain(source.uri, p) for p in _YOUTUBE_URL_PATTERNS):
                video_id = extract_video_id(source.uri)
                if video_id is not None:
                    return canonical_video_url(video_id)
            return clean_source_uri(source.uri)
        case FileSource():
            return file_source_uri(source.path)
        case ConversationSource():
            return conversation_source_uri(source.text, source.session_uri)
        case _:
            raise TypeError(f"Unsupported online source: {type(source).__name__}")


async def online_ingest(
    source: OnlineSource, user_id: PydanticObjectId
) -> Document | None:
    """Ingest one source and return its document, or ``None`` for a duplicate.

    It does not trigger extraction. The caller does.
    """

    configure_opik()
    with (
        tags(*TAGS_DATA_ONLINE),
        span("online_ingest", tags=TAGS_DATA_ONLINE, metadata=_ONLINE_METADATA),
    ):
        match source:
            case UrlSource():
                return await _ingest_url(source.uri, user_id)
            case FileSource():
                return await _ingest_file(source, user_id)
            case ConversationSource():
                return await _ingest_conversation(source, user_id)
            case _:
                raise TypeError(f"Unsupported online source: {type(source).__name__}")
