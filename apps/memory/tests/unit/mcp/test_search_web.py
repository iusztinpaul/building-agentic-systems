"""The ``search_web`` MCP tool and its CLI: the search answer, and the opt-in
ingestion of the pages it found."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner, Result

import scripts.search_web as cli_module
from tree.data.web import SearchResult
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.mcp.tools import search_web

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_FIRST, _SECOND = "https://example.com/kg", "https://example.com/graphdb"
_RESULTS = [
    SearchResult(rank=1, title="Knowledge graphs", url=_FIRST, snippet="An intro"),
    SearchResult(rank=2, title="Graph DBs", url=_SECOND, snippet="Survey"),
]
_RUN = {"flow_run_id": "fr-1", "tracking_url": "http://prefect/runs/flow-run/fr-1"}


@pytest.fixture
def request_user_id() -> PydanticObjectId:
    """The patched **Request user** seam resolves to this module's tenant."""

    return _USER_ID


class TestTool:
    @pytest.fixture(autouse=True)
    def serp(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.mcp.tools.web_search", new=AsyncMock(return_value=_RESULTS)
        )

    @pytest.fixture(autouse=True)
    def trigger(self, mocker) -> AsyncMock:
        return mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new=AsyncMock(return_value=_RUN)
        )

    async def _call(self, **kwargs: Any) -> dict[str, Any]:
        return json.loads(await search_web("graphs", MagicMock(), **kwargs))

    async def test_answers_the_results_and_ingests_nothing_by_default(
        self, serp: AsyncMock, trigger: AsyncMock
    ) -> None:
        answer = await self._call(num_results=5, country="de", language="de-DE")

        assert answer == {
            "query": "graphs",
            "results": [result.model_dump() for result in _RESULTS],
        }
        serp.assert_awaited_once_with(
            "graphs", num_results=5, country="de", language="de-DE"
        )
        trigger.assert_not_awaited()

    async def test_a_network_error_without_a_message_names_the_exception(
        self, serp: AsyncMock
    ) -> None:
        serp.side_effect = httpx.ReadTimeout("")

        assert (await self._call())["message"].endswith(": ReadTimeout")

    @pytest.mark.parametrize(
        "kwargs,urls",
        [
            ({}, [_FIRST, _SECOND]),
            ({"ingest_top_k": 1}, [_FIRST]),
            ({"ingest_top_k": 1, "ingest_urls": ["https://a", "https://b"]}, None),
        ],
        ids=["all", "top-k", "explicit-urls-win"],
    )
    async def test_ingest_submits_the_selected_urls_for_the_request_user(
        self, trigger: AsyncMock, kwargs: dict[str, Any], urls: list[str] | None
    ) -> None:
        selected = urls or kwargs["ingest_urls"]

        answer = await self._call(ingest=True, **kwargs)

        assert answer["ingest"] == {"triggered": True, "urls": selected, **_RUN}
        trigger.assert_awaited_once_with(selected, _USER_ID)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"ingest_top_k": 3},
            {"ingest_urls": ["https://a"]},
            {"ingest": True, "ingest_urls": []},
            {"ingest": True, "ingest_top_k": 0},
            {"ingest": True, "ingest_top_k": -1},
        ],
    )
    async def test_ingest_misuse_is_rejected_before_a_serp_credit_is_spent(
        self, serp: AsyncMock, trigger: AsyncMock, kwargs: dict[str, Any]
    ) -> None:
        assert (await self._call(**kwargs))["error_type"] == "invalid_input"
        serp.assert_not_awaited()
        trigger.assert_not_awaited()

    async def test_an_empty_serp_ingests_nothing(
        self, serp: AsyncMock, trigger: AsyncMock
    ) -> None:
        serp.return_value = []

        answer = await self._call(ingest=True)

        assert answer["results"] == []
        assert answer["ingest"]["triggered"] is False
        trigger.assert_not_awaited()

    @pytest.mark.parametrize(
        "exc,error",
        [
            (RuntimeError("deployment not found"), "deployment not found"),
            (httpx.ReadTimeout(""), "ReadTimeout"),
        ],
    )
    async def test_a_failed_ingest_keeps_the_search_results(
        self, trigger: AsyncMock, exc: Exception, error: str
    ) -> None:
        trigger.side_effect = exc

        answer = await self._call(ingest=True)

        assert len(answer["results"]) == 2
        assert answer["ingest"]["triggered"] is False
        assert answer["ingest"]["error"] == error


class TestCli:
    @pytest.fixture(autouse=True)
    def serp(self, mocker) -> AsyncMock:
        return mocker.patch.object(
            cli_module, "web_search", new=AsyncMock(return_value=_RESULTS)
        )

    @pytest.fixture(autouse=True)
    def trigger(self, mocker) -> AsyncMock:
        return mocker.patch.object(
            cli_module, "trigger_url_batch_ingest", new=AsyncMock(return_value=_RUN)
        )

    @pytest.fixture(autouse=True)
    def resolve_user(self, mocker) -> AsyncMock:
        return mocker.patch.object(
            cli_module, "connect_and_resolve_user", new=AsyncMock(return_value=_USER_ID)
        )

    def _invoke(self, *args: str) -> Result:
        return CliRunner().invoke(cli_module.main, ["--query", "graphs", *args])

    def test_a_plain_search_resolves_no_user_and_ingests_nothing(
        self, serp: AsyncMock, trigger: AsyncMock, resolve_user: AsyncMock
    ) -> None:
        result = self._invoke("-n", "5", "--country", "de", "--language", "de-DE")

        assert result.exit_code == 0, result.output
        serp.assert_awaited_once_with(
            "graphs", num_results=5, country="de", language="de-DE"
        )
        resolve_user.assert_not_awaited()
        trigger.assert_not_awaited()

    @pytest.mark.parametrize(
        "exc",
        [
            ValueError("query must not be empty"),
            BrightDataConfigurationError("no zone"),
            BrightDataRequestError("HTTP 503"),
            httpx.ReadTimeout(""),
            httpx.ConnectError("refused"),
        ],
        ids=lambda exc: type(exc).__name__,
    )
    def test_a_failed_search_exits_one_without_a_traceback(
        self, serp: AsyncMock, exc: Exception
    ) -> None:
        serp.side_effect = exc

        result = self._invoke()

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)

    @pytest.mark.parametrize(
        "flags,urls",
        [
            ([], [_FIRST, _SECOND]),
            (["--ingest-top-k", "1"], [_FIRST]),
            (
                ["--ingest-top-k", "1", "--ingest-urls", "https://a, https://b"],
                ["https://a", "https://b"],
            ),
        ],
        ids=["all", "top-k", "explicit-urls-win"],
    )
    def test_ingest_submits_the_selected_urls_for_the_resolved_user(
        self, trigger: AsyncMock, flags: list[str], urls: list[str]
    ) -> None:
        result = self._invoke("--ingest", *flags)

        assert result.exit_code == 0, result.output
        trigger.assert_awaited_once_with(urls, _USER_ID)

    @pytest.mark.parametrize(
        "flags",
        [
            ["--ingest-top-k", "1"],
            ["--ingest-urls", "https://a"],
            ["--ingest", "--ingest-urls", ","],
            ["--ingest", "--ingest-top-k", "0"],
        ],
    )
    def test_ingest_misuse_exits_one_before_the_search(
        self, serp: AsyncMock, trigger: AsyncMock, flags: list[str]
    ) -> None:
        assert self._invoke(*flags).exit_code == 1
        serp.assert_not_awaited()
        trigger.assert_not_awaited()

    def test_a_failed_ingest_still_exits_zero(self, trigger: AsyncMock) -> None:
        trigger.side_effect = RuntimeError("workflows not served")

        result = self._invoke("--ingest")

        assert result.exit_code == 0, result.output

    @pytest.mark.parametrize(
        "flags,expected",
        [
            (["--user-id", str(_USER_ID)], (str(_USER_ID), None)),
            (["--user-identifier", "a@b.example"], (None, "a@b.example")),
        ],
    )
    def test_ingest_resolves_the_user_named_by_the_flags(
        self,
        resolve_user: AsyncMock,
        flags: list[str],
        expected: tuple[str | None, str | None],
    ) -> None:
        self._invoke("--ingest", *flags)

        resolve_user.assert_awaited_once_with(*expected)

    def test_an_unknown_user_exits_one_before_the_search(
        self, serp: AsyncMock, resolve_user: AsyncMock
    ) -> None:
        resolve_user.side_effect = ValueError("No user found")

        result = self._invoke("--ingest")

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        serp.assert_not_awaited()
