import base64
import json
import logging
from functools import partial
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tests.unit.conftest import patch_sleep
from tree.data.web.web_serp import (
    BrightDataCooldownError,
    _resolve_bing_href,
    search,
)
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)

_COOLDOWN = (
    "This query recently failed and cannot be attempted at this time. "
    "Please try again later, after a minimum of 15 seconds."
)
_NO_RESULTS = "<ol id='b_results'><li class='b_no'>There are no results for x</li></ol>"


def _result(url: str, *, title: str = "Title", body: str = "") -> str:
    return f"<li class='b_algo'><h2><a href='{url}'>{title}</a></h2>{body}</li>"


def _page(*positions: int) -> str:
    """A Bing SERP with one organic result per position."""

    return "".join(_result(f"https://a.com/{i}") for i in positions)


def _ck_href(url: str) -> str:
    """Bing's click redirect: ``u=a1<base64url>`` with the padding stripped."""

    token = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return f"https://www.bing.com/ck/a?!&&p=0c0ffee&ptn=3&u=a1{token}&ntb=1"


def _serve(
    mocker: MockerFixture,
    *pages: str | httpx.Response | Exception,
    api_key: str = "my-key",
    zone: str = "my-serp-zone",
) -> list[dict[str, str]]:
    """Answer successive requests with ``pages``, then with Bing's no-results page.

    Returns the JSON body of every request made.
    """

    pending = iter(pages)
    payloads: list[dict[str, str]] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.brightdata.com/request"
        assert request.headers["Authorization"] == f"Bearer {api_key}"
        payloads.append(json.loads(request.content))
        reply = next(pending, _NO_RESULTS)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(200, text=reply) if isinstance(reply, str) else reply

    mocker.patch(
        "tree.data.web.web_serp.settings",
        SimpleNamespace(
            brightdata_api_key=SecretStr(api_key), brightdata_serp_zone=zone
        ),
    )
    mocker.patch(
        "tree.data.web.web_serp.httpx.AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(_handle)),
    )
    return payloads


def _offsets(payloads: list[dict[str, str]]) -> list[str]:
    return [parse_qs(urlparse(p["url"]).query)["first"][0] for p in payloads]


class TestRequest:
    @pytest.mark.parametrize(
        ("country", "language", "locale"),
        [(None, None, {}), ("us", "en-US", {"cc": ["us"], "setLang": ["en-US"]})],
        ids=["no-locale", "locale"],
    )
    async def test_asks_for_the_rendered_bing_page(
        self,
        mocker: MockerFixture,
        country: str | None,
        language: str | None,
        locale: dict[str, list[str]],
    ) -> None:
        payloads = _serve(mocker)

        await search("best laptops & more", country=country, language=language)

        [payload] = payloads
        url = urlparse(payload.pop("url"))
        assert payload == {
            "zone": "my-serp-zone",
            "format": "raw",
            "data_format": "html",
        }
        assert (url.netloc, url.path) == ("www.bing.com", "/search")
        assert parse_qs(url.query) == {
            "q": ["best laptops & more"],
            "first": ["1"],
            **locale,
        }

    @pytest.mark.parametrize(
        ("query", "num_results"), [("", 10), ("\n\t ", 10), ("python", 0)]
    )
    async def test_invalid_input_raises_before_any_request(
        self, mocker: MockerFixture, query: str, num_results: int
    ) -> None:
        payloads = _serve(mocker)

        with pytest.raises(ValueError, match="must"):
            await search(query, num_results=num_results)

        assert payloads == []

    @pytest.mark.parametrize(
        ("api_key", "zone", "missing"),
        [("", "z", "BRIGHTDATA_API_KEY"), ("k", "", "BRIGHTDATA_SERP_ZONE")],
    )
    async def test_missing_credentials_raise_before_any_request(
        self, mocker: MockerFixture, api_key: str, zone: str, missing: str
    ) -> None:
        payloads = _serve(mocker, api_key=api_key, zone=zone)

        with pytest.raises(BrightDataConfigurationError, match=missing):
            await search("python")

        assert payloads == []

    @pytest.mark.parametrize("status_code", [302, 429, 500])
    async def test_a_non_2xx_answer_raises_with_its_status(
        self, mocker: MockerFixture, status_code: int
    ) -> None:
        _serve(mocker, httpx.Response(status_code, text="boom"))

        with pytest.raises(BrightDataRequestError, match=f"{status_code}.*boom"):
            await search("python")


class TestPagination:
    async def test_advances_by_bing_s_slot_grid_with_contiguous_ranks(
        self, mocker: MockerFixture
    ) -> None:
        """Bing serves 5 to 10 results per ten-slot page, so a short page is not the end."""

        payloads = _serve(mocker, _page(*range(1, 7)), _page(*range(7, 17)))

        results = await search("python", num_results=15)

        assert [r.url for r in results] == [f"https://a.com/{i}" for i in range(1, 16)]
        assert [r.rank for r in results] == list(range(1, 16))
        assert _offsets(payloads) == ["1", "11"]

    @pytest.mark.parametrize(
        ("pages", "num_results", "found", "fetched"),
        [
            ([range(1, 11)], 3, 3, 1),
            ([range(1, 4)], 50, 3, 2),
            ([range(1, 11), range(1, 11), range(11, 21)], 15, 15, 3),
            ([range(1, 11)] * 5, 30, 10, 3),
            (
                [
                    range(1, 6),
                    range(1, 6),
                    range(6, 11),
                    range(6, 11),
                    range(11, 16),
                ],
                25,
                15,
                5,
            ),
            ([[i] for i in range(20)], 15, 4, 4),
        ],
        ids=[
            "enough-on-the-first-page",
            "stops-on-the-no-results-page",
            "tolerates-one-replayed-page",
            "stops-on-the-second-replay-in-a-row",
            "a-new-page-resets-the-tolerance",
            "caps-the-page-count",
        ],
    )
    async def test_stops_when_satisfied_exhausted_or_capped(
        self,
        mocker: MockerFixture,
        pages: list[range],
        num_results: int,
        found: int,
        fetched: int,
    ) -> None:
        payloads = _serve(mocker, *[_page(*positions) for positions in pages])

        results = await search("python", num_results=num_results)

        assert len(results) == len({r.url for r in results}) == found
        assert len(payloads) == fetched


class TestParser:
    async def test_keeps_only_unique_organic_results(
        self, mocker: MockerFixture
    ) -> None:
        """Duplicates are compared on the resolved URL, within and across pages."""

        _serve(
            mocker,
            "<div class='b_ad'><h2><a href='https://ads.example'>Ad</a></h2></div>"
            + _result("https://www.bing.com/images/search?q=x", title="Images")
            + _result("/videos/search?q=x", title="Videos")
            + _result("https://no-title.example", title="")
            + "<li class='b_algo'><h2><a>No link</a></h2></li>"
            + _result("https://a.example/p?msockid=AAA", title="First")
            + _result("https://a.example/p?msockid=BBB", title="Same page"),
            _result(_ck_href("https://a.example/p"), title="Same page again")
            + _result(_ck_href("https://b.example/"), title="Second"),
        )

        results = await search("x")

        assert [(r.rank, r.title, r.url) for r in results] == [
            (1, "First", "https://a.example/p"),
            (2, "Second", "https://b.example/"),
        ]

    @pytest.mark.parametrize(
        "body",
        [
            "<p>Ignored</p><div class='b_caption'><p>The snippet.</p></div>",
            "<p>The snippet.</p><div class='b_caption'></div>",
            "<div>The snippet.</div>",
        ],
        ids=["caption", "paragraph-beside-the-title", "bare-text"],
    )
    async def test_reads_the_snippet_from_each_bing_layout(
        self, mocker: MockerFixture, body: str
    ) -> None:
        _serve(
            mocker,
            _result("https://a.example", body=body)
            + _result("https://b.example", body="<p>Another result.</p>"),
        )

        results = await search("x")

        assert [r.snippet for r in results] == ["The snippet.", "Another result."]

    async def test_a_long_snippet_is_cut_with_an_ellipsis(
        self, mocker: MockerFixture
    ) -> None:
        _serve(mocker, _result("https://a.example", body=f"<p>{'word ' * 200}</p>"))

        [result] = await search("x")

        assert result.snippet.startswith("word word")
        assert result.snippet.endswith("...")
        assert len(result.snippet) < 400

    @pytest.mark.parametrize(
        ("page", "warns"),
        [
            (_NO_RESULTS, False),
            ("", True),
            ("<html><body>Sorry, an error occurred</body></html>", True),
            ('{"organic": []}', True),
        ],
        ids=["no-results-page", "empty-body", "error-page", "json"],
    )
    async def test_only_an_unexpected_shape_warns_and_never_leaks_the_key(
        self,
        mocker: MockerFixture,
        caplog: pytest.LogCaptureFixture,
        page: str,
        warns: bool,
    ) -> None:
        _serve(mocker, page, api_key="secret-key")

        with caplog.at_level(logging.DEBUG, logger="tree.data.web.web_serp"):
            assert await search("python") == []

        assert any(r.levelno == logging.WARNING for r in caplog.records) is warns
        assert "secret-key" not in caplog.text


class TestResolveBingHref:
    @given(path=st.text(alphabet="abcXYZ019-_/?=&é~", max_size=40))
    def test_a_click_redirect_resolves_to_its_target(self, path: str) -> None:
        url = f"https://example.com/{path}"

        assert _resolve_bing_href(_ck_href(url)) == url

    @pytest.mark.parametrize(
        ("href", "expected"),
        [
            (
                "https://www.bing.com/ck/a?!&&p=82b0&ptn=3&ver=2&hsh=4"
                "&u=a1aHR0cHM6Ly9naXRodWIuY29tL0JlYW5pZU9ETQ&ntb=1",
                "https://github.com/BeanieODM",
            ),
            ("http://example.com/a?b=1&flag=", "http://example.com/a?b=1&flag="),
            (
                "https://learn.microsoft.com/en-us/azure/",
                "https://learn.microsoft.com/en-us/azure/",
            ),
            (
                "https://a.example/p?msockid=3cd4a1&page=2&q=x+y#top",
                "https://a.example/p?page=2&q=x+y#top",
            ),
            (
                _ck_href("https://a.example/p?msockid=3cd4a1&id=7"),
                "https://a.example/p?id=7",
            ),
        ],
        ids=[
            "live-redirect",
            "direct",
            "microsoft-docs",
            "tracking-param",
            "redirect-to-a-tracked-url",
        ],
    )
    def test_resolves_to_the_clean_destination(self, href: str, expected: str) -> None:
        assert _resolve_bing_href(href) == expected

    @pytest.mark.parametrize(
        "href",
        [
            _ck_href("not a url"),
            _ck_href("javascript:alert(1)"),
            "https://www.bing.com/ck/a?!&&p=abc&u=a1!!!notbase64&ntb=1",
            "https://www.bing.com/ck/a?!&&p=abc&ntb=1",
            "https://www.bing.com/ck/a?u=zzabc",
            "javascript:void(0)",
            "/images/search?q=x",
            "https://www.bing.com/videos/search?q=x",
            "https://bing.com/maps?q=x",
            "https://microsoft.com/privacy",
            "",
        ],
    )
    def test_skips_what_is_not_an_organic_result(self, href: str) -> None:
        assert _resolve_bing_href(href) is None


class TestCooldown:
    async def test_is_waited_out_once_then_the_same_page_is_requested(
        self, mocker: MockerFixture
    ) -> None:
        sleep = patch_sleep(mocker, "tree.data.web.web_serp")
        payloads = _serve(mocker, _COOLDOWN, _page(1))

        results = await search("python")

        assert [r.url for r in results] == ["https://a.com/1"]
        assert _offsets(payloads) == ["1", "1", "11"]
        [wait] = sleep.await_args_list
        assert wait.args[0] >= 15

    async def test_a_second_cooldown_raises_bright_data_s_sentence(
        self, mocker: MockerFixture
    ) -> None:
        patch_sleep(mocker, "tree.data.web.web_serp")
        payloads = _serve(mocker, _COOLDOWN, _COOLDOWN)

        with pytest.raises(BrightDataCooldownError) as error:
            await search("python")

        assert str(error.value) == _COOLDOWN
        assert isinstance(error.value, BrightDataRequestError)
        assert len(payloads) == 2

    async def test_a_page_that_only_quotes_the_sentence_is_not_a_cooldown(
        self, mocker: MockerFixture
    ) -> None:
        sleep = patch_sleep(mocker, "tree.data.web.web_serp")
        _serve(
            mocker,
            f"<script>{'x' * 400}</script>"
            + _result("https://a.example", body=f"<p>{_COOLDOWN}</p>"),
        )

        [result] = await search("bright data cooldown")

        assert result.url == "https://a.example"
        sleep.assert_not_awaited()

    @pytest.mark.parametrize(
        "failure",
        [
            [_COOLDOWN, _COOLDOWN],
            [httpx.ReadTimeout("read timed out")],
            [httpx.ConnectError("refused")],
        ],
        ids=["cooldown", "read-timeout", "connect-error"],
    )
    async def test_a_later_page_failing_keeps_the_results_collected(
        self, mocker: MockerFixture, failure: list[str | Exception]
    ) -> None:
        patch_sleep(mocker, "tree.data.web.web_serp")
        _serve(mocker, _page(*range(1, 11)), *failure)

        results = await search("python", num_results=15)

        assert [r.url for r in results] == [f"https://a.com/{i}" for i in range(1, 11)]

    @pytest.mark.parametrize(
        "error", [httpx.ReadTimeout("read timed out"), httpx.ConnectError("refused")]
    )
    async def test_a_network_error_on_the_first_page_raises(
        self, mocker: MockerFixture, error: Exception
    ) -> None:
        _serve(mocker, error)

        with pytest.raises(type(error)):
            await search("python", num_results=15)
