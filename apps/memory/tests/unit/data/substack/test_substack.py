from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from beanie import PydanticObjectId
from pymongo.errors import DuplicateKeyError
from pytest_mock import MockerFixture

from tree.data.substack.substack import (
    entry_content_html,
    extract_document,
    extract_document_from_html,
    extract_references,
    fetch_article,
    fetch_feed,
    html_to_plain_text,
    load_document,
    parse_date,
    resolve_references,
)
from tree.entities.documents import Document, SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_URL = "https://example.substack.com/p/my-article"

_RSS_ITEM = "<item><title>Entry 1</title><link>https://example.com/1</link></item>"


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({"content": [{"value": "<p>Body</p>"}]}, "<p>Body</p>"),
        ({"title": "No content"}, ""),
        ({"content": []}, ""),
    ],
    ids=["content", "missing", "empty-list"],
)
def test_entry_content_html(entry: dict[str, Any], expected: str) -> None:
    assert entry_content_html(entry) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<p>Hello <b>world</b></p>", "Hello world"),
        ("<p>Line 1</p>\n\n<p>Line 2<br>Line 3</p>", "Line 1\nLine 2\nLine 3"),
        ("", ""),
    ],
    ids=["inline-tags", "blocks-become-lines", "empty"],
)
def test_html_to_plain_text(html: str, expected: str) -> None:
    assert html_to_plain_text(html) == expected


def test_extract_references_keeps_unique_web_links_in_order() -> None:
    html = (
        '<a href="https://b.example">1</a><a href="mailto:x@y.z">2</a>'
        '<a href="https://a.example">3</a><a href="https://b.example">4</a><a>5</a>'
    )

    assert extract_references(html) == ["https://b.example", "https://a.example"]


class TestParseDate:
    @pytest.mark.parametrize("zone", ["GMT", "+0000", "-0000"])
    def test_reads_the_feed_s_publication_date(self, zone: str) -> None:
        """``-0000`` is UTC too, but the standard parser returns it naive."""

        parsed = parse_date({"published": f"Tue, 24 Feb 2026 12:02:13 {zone}"})

        assert parsed == datetime(2026, 2, 24, 12, 2, 13, tzinfo=UTC)

    @pytest.mark.parametrize("entry", [{}, {"published": "not-a-date"}])
    def test_an_unusable_date_falls_back_to_now(self, entry: dict[str, Any]) -> None:
        assert datetime.now(tz=UTC) - parse_date(entry) < timedelta(minutes=1)


class TestExtractDocument:
    def test_maps_a_feed_entry(self) -> None:
        doc = extract_document(
            {
                "title": "Test Article",
                "link": _URL,
                "summary": "A short subtitle.",
                "author": "Paul Iusztin",
                "published": "Tue, 24 Feb 2026 12:02:13 GMT",
                "content": [{"value": "<p>Hello <strong>world</strong>.</p>"}],
            },
            _USER_ID,
        )

        assert doc.source_type == SourceType.SUBSTACK
        assert (doc.source_uri, doc.user_id) == (_URL, _USER_ID)
        assert (doc.title, doc.summary) == ("Test Article", "A short subtitle.")
        assert doc.content == "Hello world."
        assert doc.authors == ["Paul Iusztin"]
        assert doc.date == datetime(2026, 2, 24, 12, 2, 13, tzinfo=UTC)

    def test_an_entry_without_a_body_falls_back_to_its_summary(self) -> None:
        doc = extract_document({"summary": "A short subtitle."}, _USER_ID)

        assert doc.content == "A short subtitle."
        assert doc.authors == ["Unknown"]


class TestExtractDocumentFromHtml:
    def test_reads_the_open_graph_metadata_and_the_body(self) -> None:
        doc, body_html = extract_document_from_html(
            """
            <html><head>
                <title>Ignored tab title</title>
                <meta property="og:title" content="My Substack Article" />
                <meta property="og:description" content="A great summary." />
                <meta name="author" content="Paul Iusztin" />
                <meta property="article:published_time" content="2026-03-15T10:00:00" />
            </head><body>
                <nav>Menu</nav>
                <div class="body"><p>Hello <a href="https://x.example">you</a>.</p></div>
            </body></html>
            """,
            _URL,
            _USER_ID,
        )

        assert doc.source_type == SourceType.SUBSTACK
        assert (doc.source_uri, doc.user_id) == (_URL, _USER_ID)
        assert (doc.title, doc.summary) == ("My Substack Article", "A great summary.")
        assert doc.authors == ["Paul Iusztin"]
        assert doc.date == datetime(2026, 3, 15, 10, tzinfo=UTC)
        assert doc.content == "Hello you."
        assert extract_references(body_html) == ["https://x.example"]

    def test_falls_back_to_the_plain_html_elements(self) -> None:
        doc, _ = extract_document_from_html(
            """
            <html><head><title>Tab title</title></head><body>
                <time datetime="2025-06-01T08:00:00+00:00">June 1</time>
                <article><p>Article content.</p></article>
            </body></html>
            """,
            _URL,
            _USER_ID,
        )

        assert (doc.title, doc.summary) == ("Tab title", "Tab title")
        assert doc.content == "Article content."
        assert doc.authors == ["Unknown"]
        assert doc.date == datetime(2025, 6, 1, 8, tzinfo=UTC)

    def test_an_empty_page_still_yields_a_dated_document(self) -> None:
        doc, body_html = extract_document_from_html(
            "<html><body></body></html>", _URL, _USER_ID
        )

        assert (doc.title, doc.content, body_html) == ("", "", "")
        assert doc.date is not None
        assert datetime.now(tz=UTC) - doc.date < timedelta(minutes=1)


def _serve(mocker: MockerFixture, response: httpx.Response) -> None:
    """Answer every ``httpx`` request of the Substack module with ``response``."""

    mocker.patch(
        "tree.data.substack.substack.httpx.AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(lambda _: response)),
    )


class TestFetch:
    @pytest.mark.parametrize(
        ("xml", "titles"),
        [
            (f"<rss><channel>{_RSS_ITEM}</channel></rss>", ["Entry 1"]),
            (f"<rss><channel>{_RSS_ITEM}", ["Entry 1"]),
            ("<rss version='2.0'><channel></channel></rss>", []),
        ],
        ids=["well-formed", "malformed-but-recoverable", "empty"],
    )
    async def test_a_feed_yields_its_entries(
        self, mocker: MockerFixture, xml: str, titles: list[str]
    ) -> None:
        _serve(mocker, httpx.Response(200, text=xml))

        entries = await fetch_feed("https://example.com/feed")

        assert [entry["title"] for entry in entries] == titles

    async def test_an_unparsable_feed_raises(self, mocker: MockerFixture) -> None:
        _serve(mocker, httpx.Response(200, text="not xml"))

        with pytest.raises(ValueError, match="Failed to parse RSS feed"):
            await fetch_feed("https://example.com/feed")

    async def test_an_article_yields_its_html(self, mocker: MockerFixture) -> None:
        _serve(mocker, httpx.Response(200, text="<html>content</html>"))

        assert await fetch_article(_URL) == "<html>content</html>"

    @pytest.mark.parametrize("fetch", [fetch_feed, fetch_article])
    async def test_an_http_error_raises(
        self, mocker: MockerFixture, fetch: Any
    ) -> None:
        _serve(mocker, httpx.Response(404, text=f"<rss>{_RSS_ITEM}</rss>"))

        with pytest.raises(httpx.HTTPStatusError):
            await fetch(_URL)


async def test_a_latent_placeholder_created_mid_load_is_upgraded(
    mocker: MockerFixture,
) -> None:
    """Another article of the batch links here, and inserts a placeholder first."""

    doc = Document(source_type=SourceType.SUBSTACK, source_uri=_URL, user_id=_USER_ID)
    placeholder = Document(
        id=PydanticObjectId(),
        source_type=SourceType.LATENT,
        source_uri=_URL,
        user_id=_USER_ID,
    )
    mocker.patch.object(
        Document, "find_one", new_callable=AsyncMock, side_effect=[None, placeholder]
    )
    mocker.patch.object(
        Document,
        "insert",
        new_callable=AsyncMock,
        side_effect=DuplicateKeyError("dup"),
    )
    replace = mocker.patch.object(Document, "replace", new_callable=AsyncMock)

    result = await load_document(doc, {"content": [{"value": ""}]})

    assert result is doc
    assert (doc.id, doc.source_type) == (placeholder.id, SourceType.SUBSTACK)
    replace.assert_awaited_once()


async def test_a_tracked_reference_resolves_to_the_existing_clean_row(
    mocker: MockerFixture,
) -> None:
    existing = Document(
        source_type=SourceType.WEB,
        source_uri="https://example.com/post",
        user_id=_USER_ID,
    )
    find_one = mocker.patch.object(
        Document, "find_one", new_callable=AsyncMock, return_value=existing
    )

    result = await resolve_references(
        ["https://example.com/post?utm_source=substack"], _USER_ID
    )

    assert result == [existing]
    find_one.assert_awaited_once_with(
        {"user_id": _USER_ID, "source_uri": "https://example.com/post"}
    )
