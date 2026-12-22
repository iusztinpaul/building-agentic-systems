from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tree.data.web.web import (
    _derive_summary,
    _derive_title,
    fetch_and_extract_web,
    load_web_document,
)
from tree.entities.documents import Document, SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")

_RICH_HTML = (
    "<html><head><title>A Great Article Title</title>"
    '<meta property="og:title" content="A Great Article Title"></head><body>'
    '<nav><a href="/a">Welcome!</a><a href="/b">Installation</a></nav>'
    "<main><article><h1>A Great Article</h1>"
    + "".join(
        f"<p>Paragraph {n} of the article body explains part {n} of the feature in "
        "enough detail that the extraction clears the thinness threshold.</p>"
        for n in ("one", "two", "three")
    )
    + "</article></main></body></html>"
)


@pytest.mark.parametrize(
    ("markdown", "url", "title"),
    [
        ("Intro\n\n#   The Real Title  \n\nBody", "https://e.com/x", "The Real Title"),
        ("## Only a subheading", "https://e.com/a/staff-engineer/", "Staff Engineer"),
        ("No headings", "https://example.com/", "Example.Com"),
    ],
    ids=["first-h1", "url-tail", "host"],
)
def test_derive_title(markdown: str, url: str, title: str) -> None:
    assert _derive_title(markdown, url) == title


class TestDeriveSummary:
    @given(body=st.text(alphabet="ab \n\t", max_size=700))
    def test_is_a_bounded_single_line_prefix_of_the_body(self, body: str) -> None:
        summary = _derive_summary(body)

        assert len(summary) <= 300
        assert not {"\n", "\t"} & set(summary)
        assert "  " not in summary
        assert "".join(body.split()).startswith("".join(summary.split()))

    def test_keeps_a_short_body_whole(self) -> None:
        assert _derive_summary("Line one.\n\nLine   two.") == "Line one. Line two."


class TestFetchAndExtractWeb:
    @pytest.fixture
    def page(self, mocker: MockerFixture) -> dict[str, str]:
        """The page the Unlocker serves, per ``data_format``; every read is billable."""

        page = {"html": _RICH_HTML}

        async def _fetch(url: str, *, data_format: str) -> str:
            return page.pop(data_format)

        mocker.patch("tree.data.web.web.fetch_url", _fetch)
        return page

    async def test_a_rich_page_costs_one_request_and_keeps_only_its_article(
        self, page: dict[str, str]
    ) -> None:
        page["markdown"] = "whole-page fallback"

        doc = await fetch_and_extract_web("https://example.com/posts/great", _USER_ID)

        assert set(page) == {"markdown"}
        assert doc.source_type == SourceType.WEB
        assert doc.source_uri == "https://example.com/posts/great"
        assert doc.user_id == _USER_ID
        assert doc.title == "A Great Article Title"
        assert doc.content.startswith("# A Great Article")
        assert "Paragraph three" in doc.content
        assert "Installation" not in doc.content
        assert doc.summary is not None
        assert doc.summary.startswith("# A Great Article Paragraph one")
        assert doc.metadata["extraction"] == "trafilatura"
        assert doc.date is not None
        assert datetime.now(tz=UTC) - doc.date < timedelta(minutes=1)

    @pytest.mark.parametrize(
        ("head", "title"),
        [("<title>Maintenance</title>", "Maintenance"), ("", "Notice")],
        ids=["page-title", "markdown-h1"],
    )
    async def test_a_thin_page_falls_back_to_the_whole_page_markdown(
        self, page: dict[str, str], head: str, title: str
    ) -> None:
        page["html"] = f"<html><head>{head}</head><body><main>ok</main></body></html>"
        page["markdown"] = "# Notice\n\nThe site is down."

        doc = await fetch_and_extract_web("https://example.com/x", _USER_ID)

        assert doc.content == "# Notice\n\nThe site is down."
        assert doc.title == title
        assert doc.metadata["extraction"] == "brightdata_markdown"


class TestLoadWebDocument:
    @pytest.fixture
    def doc(self) -> Document:
        return Document(
            source_type=SourceType.WEB,
            source_uri="https://example.com/x",
            user_id=_USER_ID,
            title="Title",
            summary="body",
            content="body",
            metadata={"extraction": "trafilatura"},
        )

    @pytest.fixture
    def documents(self, mocker: MockerFixture) -> AsyncMock:
        """The ``documents`` collection, empty until ``find_one`` is told otherwise."""

        collection = AsyncMock()
        collection.find_one.return_value = None
        for method in ("find_one", "insert", "replace"):
            mocker.patch.object(Document, method, getattr(collection, method))
        return collection

    async def test_a_new_page_is_inserted(
        self, doc: Document, documents: AsyncMock
    ) -> None:
        assert await load_web_document(doc) is doc

        documents.find_one.assert_awaited_once_with(
            {"user_id": _USER_ID, "source_uri": "https://example.com/x"}
        )
        documents.insert.assert_awaited_once()

    @pytest.mark.parametrize("source_type", [SourceType.WEB, SourceType.SUBSTACK])
    async def test_a_page_any_pipeline_already_ingested_is_skipped(
        self, doc: Document, documents: AsyncMock, source_type: SourceType
    ) -> None:
        documents.find_one.return_value = Document(
            source_type=source_type, source_uri=doc.source_uri, user_id=_USER_ID
        )

        assert await load_web_document(doc) is None

        documents.insert.assert_not_awaited()
        documents.replace.assert_not_awaited()

    async def test_a_latent_reference_is_upgraded_in_place(
        self, doc: Document, documents: AsyncMock
    ) -> None:
        latent = Document(
            id=PydanticObjectId(),
            source_type=SourceType.LATENT,
            source_uri=doc.source_uri,
            user_id=_USER_ID,
            metadata={"cited_by": "abc"},
        )
        documents.find_one.return_value = latent

        result = await load_web_document(doc)

        assert result is not None
        assert result.id == latent.id
        assert result.source_type == SourceType.WEB
        assert (result.title, result.summary, result.content) == (
            "Title",
            "body",
            "body",
        )
        assert result.metadata == {"cited_by": "abc", "extraction": "trafilatura"}
        documents.replace.assert_awaited_once()
        documents.insert.assert_not_awaited()
