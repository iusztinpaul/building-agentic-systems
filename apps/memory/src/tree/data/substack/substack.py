"""Fetching, parsing and loading of Substack RSS entries and single articles.

Both kinds become a ``(Document, raw_entry)`` pair and share
:func:`load_document`.
"""

import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import feedparser
import httpx
from beanie import PydanticObjectId
from bs4 import BeautifulSoup
from pymongo.errors import DuplicateKeyError

from tree.data.persist import insert_or_upgrade_latent
from tree.entities.documents import Document, SourceType, clean_source_uri

logger = logging.getLogger(__name__)

URL_PATTERN = re.compile(r"https?://[^\s\"'>]+")

_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "blockquote"}

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def html_to_plain_text(html: str) -> str:
    if not html:
        return ""

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_before("\n")
        tag.append("\n")
    for br in soup.find_all("br"):
        br.replace_with("\n")

    text = soup.get_text()
    lines = [line.strip() for line in text.splitlines()]

    return "\n".join(line for line in lines if line)


def extract_references(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    for tag in soup.find_all("a", href=True):
        href = tag["href"]
        if URL_PATTERN.match(href):
            urls.append(href)

    return list(dict.fromkeys(urls))


def parse_date(entry: dict) -> datetime:
    """Return the publication date, or the current time when there is none.

    ``-0000`` means UTC with an unknown local zone. The standard parser returns
    a naive datetime for it.
    """

    published = entry.get("published", "")
    if published:
        try:
            parsed = parsedate_to_datetime(published)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError, TypeError:
            pass

    return datetime.now(tz=timezone.utc)


def entry_content_html(raw_entry: dict) -> str:
    """Return the body HTML, or ``""`` when the entry has none.

    ``content`` can be present but empty.
    """

    content = raw_entry.get("content") or [{}]

    return content[0].get("value", "")


def extract_document(raw_entry: dict, user_id: PydanticObjectId) -> Document:
    content_html = entry_content_html(raw_entry)
    if not content_html:
        content_html = raw_entry.get("summary", "")

    return Document(
        source_type=SourceType.SUBSTACK,
        source_uri=raw_entry.get("link", ""),
        user_id=user_id,
        title=raw_entry.get("title", ""),
        summary=raw_entry.get("summary", raw_entry.get("title", "")),
        content=html_to_plain_text(content_html),
        authors=[raw_entry.get("author", "Unknown")],
        date=parse_date(raw_entry),
    )


async def resolve_references(
    uris: list[str], user_id: PydanticObjectId
) -> list[Document]:
    ref_docs: list[Document] = []
    for raw_uri in uris:
        uri = clean_source_uri(raw_uri)
        existing = await Document.find_one({"user_id": user_id, "source_uri": uri})
        if existing:
            ref_docs.append(existing)
            continue

        try:
            latent_doc = Document(
                source_type=SourceType.LATENT,
                source_uri=uri,
                user_id=user_id,
            )
            await latent_doc.insert()
            ref_docs.append(latent_doc)
            logger.debug("Created latent document: %s", uri)
        except DuplicateKeyError:
            existing = await Document.find_one({"user_id": user_id, "source_uri": uri})
            if existing:
                ref_docs.append(existing)

    return ref_docs


async def load_document(doc: Document, raw_entry: dict) -> Document | None:
    existing = await Document.find_one(
        {"user_id": doc.user_id, "source_uri": doc.source_uri}
    )
    if existing and existing.source_type != SourceType.LATENT:
        logger.debug("Skipping duplicate: %s", doc.source_uri)
        return None

    content_html = entry_content_html(raw_entry)
    ref_uris = [
        uri for uri in extract_references(content_html) if uri != doc.source_uri
    ]
    doc.references = await resolve_references(ref_uris, doc.user_id)

    if existing:
        doc.id = existing.id
        await doc.replace()
        logger.info("Upgraded latent document: %s", doc.source_uri)
    else:
        if await insert_or_upgrade_latent(doc) is None:
            return None
        logger.info("Ingested: %s", doc.source_uri)

    return doc


async def fetch_feed(source_uri: str) -> list[dict]:
    logger.info("Fetching RSS feed: %s", source_uri)

    async with httpx.AsyncClient() as client:
        response = await client.get(source_uri, follow_redirects=True, timeout=30)
        response.raise_for_status()

    feed = feedparser.parse(response.text)
    if feed.bozo and not feed.entries:
        raise ValueError(
            f"Failed to parse RSS feed from {source_uri}: {feed.bozo_exception}"
        )

    return list(feed.entries)


async def fetch_article(article_url: str) -> str:
    logger.info("Fetching Substack article: %s", article_url)

    async with httpx.AsyncClient() as client:
        response = await client.get(article_url, follow_redirects=True, timeout=30)
        response.raise_for_status()

    return response.text


def _extract_meta(soup: BeautifulSoup, property_name: str) -> str:
    tag = soup.find("meta", attrs={"property": property_name})
    if tag and tag.get("content"):
        return tag["content"]

    tag = soup.find("meta", attrs={"name": property_name})
    if tag and tag.get("content"):
        return tag["content"]

    return ""


def _parse_iso_utc(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_article_date(soup: BeautifulSoup) -> datetime:
    candidates = [
        _extract_meta(soup, "article:published_time"),
        _extract_meta(soup, "og:article:published_time"),
    ]

    time_tag = soup.find("time")
    if time_tag:
        candidates.append(time_tag.get("datetime", ""))
        text = time_tag.get_text(strip=True)
        if _ISO_DATE_RE.match(text):
            candidates.append(text)

    for candidate in candidates:
        parsed = _parse_iso_utc(candidate)
        if parsed:
            return parsed

    return datetime.now(tz=timezone.utc)


def _extract_article_body(soup: BeautifulSoup) -> str:
    body = soup.find("div", class_="body")
    if body:
        return str(body)

    body = soup.find("article")
    if body:
        return str(body)

    return ""


def extract_document_from_html(
    html: str, article_url: str, user_id: PydanticObjectId
) -> tuple[Document, str]:
    """Return the article's document and its body HTML.

    :func:`load_document` extracts the references from the body HTML.
    """

    soup = BeautifulSoup(html, "html.parser")

    title = _extract_meta(soup, "og:title") or _extract_meta(soup, "twitter:title")
    if not title:
        title_tag = soup.find("title")
        title = title_tag.get_text(strip=True) if title_tag else ""

    summary = (
        _extract_meta(soup, "og:description")
        or _extract_meta(soup, "twitter:description")
        or _extract_meta(soup, "description")
    )

    author = (
        _extract_meta(soup, "author")
        or _extract_meta(soup, "article:author")
        or "Unknown"
    )

    body_html = _extract_article_body(soup)

    doc = Document(
        source_type=SourceType.SUBSTACK,
        source_uri=article_url,
        user_id=user_id,
        title=title,
        summary=summary or title,
        content=html_to_plain_text(body_html),
        authors=[author],
        date=_parse_article_date(soup),
    )

    return doc, body_html


def as_feed_entry(body_html: str) -> dict:
    """Wrap scraped body HTML in the feed-entry shape that :func:`load_document` reads."""

    return {"content": [{"value": body_html}]}


async def load_article_document(doc: Document, body_html: str) -> Document | None:
    return await load_document(doc, as_feed_entry(body_html))


async def fetch_and_extract(
    article_url: str, user_id: PydanticObjectId
) -> tuple[Document, str]:
    html = await fetch_article(article_url)

    return extract_document_from_html(html, article_url, user_id)
