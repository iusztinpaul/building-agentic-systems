"""Fetch a web page, build a ``Document`` from its main content, and persist it."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from urllib.parse import urlparse

from beanie import PydanticObjectId

from tree.data.web.web_extract import extract_main_content, page_title
from tree.data.web.web_unlocker import fetch_url
from tree.data.web.x_post import fetch_x_post, is_x_post
from tree.data.persist import insert_or_upgrade_latent
from tree.entities.documents import Document, SourceType

logger = logging.getLogger(__name__)

_SUMMARY_MAX_CHARS = 300
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)
_WHITESPACE_RE = re.compile(r"\s+")


def _derive_title(markdown: str, url: str) -> str:
    match = _H1_RE.search(markdown)
    if match:
        title = match.group(1).strip()
        title = title.lstrip("#").strip()
        if title:
            return title

    parsed = urlparse(url)
    segments = [seg for seg in parsed.path.split("/") if seg]
    if segments:
        tail = segments[-1]
        return tail.replace("-", " ").replace("_", " ").title()

    return parsed.netloc.title() if parsed.netloc else url


def _derive_summary(markdown: str) -> str:
    if not markdown:
        return ""

    collapsed = _WHITESPACE_RE.sub(" ", markdown).strip()
    return collapsed[:_SUMMARY_MAX_CHARS]


async def fetch_and_extract_web(url: str, user_id: PydanticObjectId) -> Document:
    """Build an unsaved ``Document`` from the main content of ``url``.

    When the extracted content is too thin, the page is fetched again as Bright
    Data's whole-page markdown. That second request is also billed.

    Extraction is synchronous CPU work, so it runs in a thread to keep the event
    loop free.

    An X post comes from its own scraper, because the Unlocker often returns the
    login wall of a post.
    """

    if is_x_post(url):
        return await fetch_x_post(url, user_id)

    html = await fetch_url(url, data_format="html")
    extracted = await asyncio.to_thread(extract_main_content, html, url)
    if extracted is not None:
        markdown = extracted.markdown
        metadata_title = extracted.title
        metadata = {
            "extraction": "trafilatura",
            "extraction_variant": extracted.variant,
        }
    else:
        logger.warning(
            "Main-content extraction too thin for %s — falling back to Bright Data "
            "markdown (second Unlocker request)",
            url,
        )
        markdown = await fetch_url(url, data_format="markdown")
        metadata_title = await asyncio.to_thread(page_title, html)
        metadata = {"extraction": "brightdata_markdown"}

    title = metadata_title or _derive_title(markdown, url)
    summary = _derive_summary(markdown)

    return Document(
        source_type=SourceType.WEB,
        source_uri=url,
        user_id=user_id,
        title=title,
        summary=summary,
        content=markdown,
        authors=["Unknown"],
        date=datetime.now(tz=UTC),
        metadata=metadata,
    )


async def load_web_document(doc: Document) -> Document | None:
    """Persist ``doc``, or return ``None`` when the user already has the page.

    A ``LATENT`` placeholder is upgraded in place. An upsert would silently
    overwrite documents that other pipelines promoted.
    """

    existing = await Document.find_one(
        {"user_id": doc.user_id, "source_uri": doc.source_uri}
    )
    if existing is not None:
        if existing.source_type != SourceType.LATENT:
            logger.info("Web URL already ingested: %s", doc.source_uri)
            return None

        existing.source_type = SourceType.WEB
        existing.title = doc.title
        existing.summary = doc.summary
        existing.content = doc.content
        existing.authors = doc.authors
        existing.metadata = {**existing.metadata, **doc.metadata}
        existing.date = datetime.now(tz=UTC)
        await existing.replace()
        logger.info("Upgraded LATENT document for web URL: %s", doc.source_uri)
        return existing

    if await insert_or_upgrade_latent(doc) is None:
        logger.info("Web URL already ingested (race condition): %s", doc.source_uri)
        return None

    logger.info("Ingested web document: %s", doc.source_uri)
    return doc
