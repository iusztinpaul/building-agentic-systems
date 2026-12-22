import pytest
from pytest_mock import MockerFixture

from tree.data.web.web_extract import (
    MAX_HEADING_CHARS,
    MIN_EXTRACTED_CHARS,
    extract_main_content,
    page_title,
)

_URL = "https://docs.example.com/apps/low-level"
_BODY = "Body paragraph. " * 30
_STEPS = [
    f"<p>Paragraph {n} explains step {n} of installing the server, configuring its "
    "transport and calling a tool from the client.</p>"
    for n in ("one", "two", "three", "four")
]
_NAV = '<nav><a href="/a">Welcome!</a><a href="/b">Installation</a></nav>'

_ARTICLE = (
    '<html><head><meta property="og:title" content="Low-level Apps Guide"></head><body>'
    + _NAV
    + '<aside><a href="/s">SidebarOne</a></aside>'
    "<main><article><h1>Low-level MCP Apps</h1>" + "".join(_STEPS) + "<p>See the "
    '<a href="https://docs.example.com/apps/overview">apps overview</a> first, for the '
    "high-level picture.</p><ul><li>First bullet item</li><li>Second one</li></ul>"
    "<table><tr><th>Name</th><th>Value</th></tr><tr><td>alpha</td><td>1</td></tr>"
    "<tr><td>beta</td><td>2</td></tr></table></article></main>"
    '<footer><a href="/f">FooterPrivacy</a></footer></body></html>'
)


def _mintlify_code(code: str) -> str:
    """A code block whose Tailwind wrappers match trafilatura's discard rules."""

    return (
        '<div class="code-block mt-5 not-prose print:print-color-exact">'
        '<div role="presentation" class="size-full py-3.5 px-4 overflow-y-hidden! '
        'base-ui-disable-scrollbar" style="overflow:scroll">'
        f'<div class="font-mono whitespace-pre"><pre class="shiki"><code>{code}'
        "</code></pre></div></div></div>"
    )


_MINTLIFY_LIKE = (
    f"<html><head><title>Deploy Guide</title></head><body>{_NAV}"
    '<main><div id="content" class="mdx-content prose empty:hidden">'
    f"<h1>Deploy Guide</h1>{_STEPS[0]}"
    + _mintlify_code("pip install fastmcp\nfastmcp run server.py")
    + _STEPS[1]
    + _STEPS[2]
    + _mintlify_code("fastmcp login")
    + f"{_STEPS[3]}</div></main></body></html>"
)

_BLOG_LIKE = (
    f"<html><head><title>A Blog Post</title></head><body>{_NAV}"
    '<div id="wrapper"><div id="primary"><div class="entry entryPage">'
    f"<h1>A Blog Post</h1>{_STEPS[0]}"
    '<div class="highlight highlight-source-shell"><pre>uv run tool.py --flag</pre></div>'
    + _STEPS[1]
    + '<div class="highlight highlight-source-python"><pre>import click\n'
    "print(click)</pre></div>"
    f"{_STEPS[2]}<div><pre># /// script\n# requires-python = 3.12</pre></div>"
    f"{_STEPS[3]}</div></div>"
    '<div id="secondary"><a href="/x">Recent articles</a></div></div></body></html>'
)


def _stub_extraction(mocker: MockerFixture, *markdown: str) -> None:
    """Make successive ``trafilatura`` runs return ``markdown``."""

    mocker.patch(
        "tree.data.web.web_extract.trafilatura.extract", side_effect=list(markdown)
    )


class TestMainContent:
    def test_keeps_the_article_as_markdown_and_drops_the_chrome(self) -> None:
        page = extract_main_content(_ARTICLE, _URL)

        assert page is not None
        assert page.title == "Low-level Apps Guide"
        assert page.markdown.startswith("# Low-level MCP Apps")
        for kept in (
            "Paragraph four explains",
            "[apps overview](https://docs.example.com/apps/overview)",
            "- First bullet item",
            "| alpha | 1 |",
        ):
            assert kept in page.markdown
        for dropped in ("Welcome!", "SidebarOne", "FooterPrivacy"):
            assert dropped not in page.markdown

    @pytest.mark.parametrize(
        "html", ["", "   ", "\x00\x01 not html", "<html><body><p>ok</p></body></html>"]
    )
    def test_an_empty_or_thin_page_yields_nothing(self, html: str) -> None:
        assert extract_main_content(html, _URL) is None

    @pytest.mark.parametrize(
        ("shortfall", "kept"), [(1, False), (0, True)], ids=["below", "at-threshold"]
    )
    def test_whitespace_does_not_count_towards_the_threshold(
        self, mocker: MockerFixture, shortfall: int, kept: bool
    ) -> None:
        letters = MIN_EXTRACTED_CHARS - len("#T") - shortfall
        _stub_extraction(mocker, "# T\n\n" + " \n\t ".join("x" * letters))

        assert (extract_main_content(_ARTICLE, _URL) is not None) is kept

    def test_a_metadata_error_only_costs_the_title(self, mocker: MockerFixture) -> None:
        mocker.patch(
            "tree.data.web.web_extract.trafilatura.extract_metadata",
            side_effect=ValueError("boom"),
        )

        page = extract_main_content(_ARTICLE, _URL)

        assert page is not None
        assert page.title is None
        assert page.markdown.startswith("# Low-level MCP Apps")

    def test_page_title_of_an_empty_page_is_none(self) -> None:
        assert page_title("") is None


class TestHeading:
    """Markdown extracted without an H1 gets one from the page."""

    @pytest.mark.parametrize(
        ("html", "heading"),
        [
            (
                '<head><meta property="og:title" content="Tab"></head>'
                "<body><h1>Custom\n HTML  Apps</h1></body>",
                "Custom HTML Apps",
            ),
            ("<title>Tab</title>", "Tab"),
            ("<title>##   evil [x](y)</title>", "evil [x](y)"),
            (f"<h1>{'T' * 1000}</h1>", "T" * MAX_HEADING_CHARS),
        ],
        ids=["page-h1", "metadata-title", "leading-hashes", "too-long"],
    )
    def test_is_prepended(self, mocker: MockerFixture, html: str, heading: str) -> None:
        _stub_extraction(mocker, _BODY)

        page = extract_main_content(f"<html>{html}</html>", _URL)

        assert page is not None
        assert page.markdown == f"# {heading}\n\n{_BODY}"

    @pytest.mark.parametrize(
        ("html", "markdown"),
        [
            ("<h1>Other Heading</h1>", f"# Already There\n\n{_BODY}"),
            ("<p>No heading or title</p>", _BODY),
            ("<head><title>###</title></head><body><p>x</p></body>", _BODY),
        ],
        ids=["already-has-one", "nothing-to-use", "only-hashes"],
    )
    def test_is_left_alone(
        self, mocker: MockerFixture, html: str, markdown: str
    ) -> None:
        _stub_extraction(mocker, markdown)

        page = extract_main_content(f"<html>{html}</html>", _URL)

        assert page is not None
        assert page.markdown == markdown


class TestCodeBlocks:
    """A second run, without the wrappers' classes, wins only by keeping more code."""

    def test_code_lost_to_its_wrappers_is_recovered(self) -> None:
        page = extract_main_content(_MINTLIFY_LIKE, _URL)

        assert page is not None
        assert page.variant == "pre_unwrapped"
        assert "```\npip install fastmcp\nfastmcp run server.py\n```" in page.markdown
        assert "Welcome!" not in page.markdown

    def test_the_default_run_wins_when_unwrapping_would_lose_code(self) -> None:
        page = extract_main_content(_BLOG_LIKE, _URL)

        assert page is not None
        assert page.variant == "default"
        assert "```\nimport click\nprint(click)\n```" in page.markdown

    def test_the_default_run_wins_a_tie(self, mocker: MockerFixture) -> None:
        _stub_extraction(mocker, f"# Default\n\n{_BODY}", f"# Unwrapped\n\n{_BODY}")

        page = extract_main_content("<html><body><pre>x</pre></body></html>", _URL)

        assert page is not None
        assert page.markdown.startswith("# Default")
