"""Unit tests for the ``search_web`` MCP tool and its CLI wrapper.

The MCP tool is exercised by calling its underlying coroutine directly with
``tree.data.web.web_serp.search`` mocked — we do not spin up the FastMCP
server here. End-to-end MCP testing lives in the integration suite.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from beanie import PydanticObjectId
from click.testing import CliRunner

from tree.data.web import SearchResult
from tree.data.web.web_serp import BrightDataCooldownError
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def request_user_id() -> PydanticObjectId:
    """The patched **Request user** seam resolves to this module's tenant."""

    return _USER_ID


# ---------------------------------------------------------------------------
# MCP tool tests — call the registered tool's underlying function directly.
# ---------------------------------------------------------------------------


def _sample_results() -> list[SearchResult]:
    return [
        SearchResult(
            rank=1,
            title="Knowledge graphs",
            url="https://example.com/kg",
            snippet="An intro",
        ),
        SearchResult(
            rank=2,
            title="Graph DBs",
            url="https://example.com/graphdb",
            snippet="Survey",
        ),
    ]


def _make_ctx() -> MagicMock:
    """Build a mock FastMCP Context.

    The user comes from the **Request user** seam (patched in ``conftest.py``
    to resolve to ``_USER_ID`` via the ``request_user_id`` override below), so
    the lifespan context carries none.
    """

    ctx = MagicMock()
    ctx.lifespan_context = {}
    return ctx


def _get_tool_callable():
    """Return the underlying coroutine for the registered ``search_web`` tool.

    FastMCP wraps the function in a ``FunctionTool``; the original coroutine is
    available as the ``.fn`` attribute on the wrapped object.
    """

    from tree.mcp.tools import search_web

    return getattr(search_web, "fn", search_web)


class TestSearchWebMcpTool:
    async def test_returns_json_payload_on_success(self, mocker) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()(
            "knowledge graphs",
            ctx,
            num_results=5,
        )

        payload = json.loads(raw)
        # Bing is the only engine (ADR-013 §1): a constant key carries nothing.
        assert set(payload) == {"query", "results"}
        assert payload["query"] == "knowledge graphs"
        assert len(payload["results"]) == 2
        first = payload["results"][0]
        assert first["rank"] == 1
        assert first["title"] == "Knowledge graphs"
        assert first["url"] == "https://example.com/kg"
        assert first["snippet"] == "An intro"

        mock_search.assert_awaited_once()
        kwargs = mock_search.await_args.kwargs
        assert "engine" not in kwargs
        assert kwargs["num_results"] == 5
        assert kwargs["country"] is None
        assert kwargs["language"] is None

    async def test_passes_locale_kwargs(self, mocker) -> None:
        mock_search = AsyncMock(return_value=[])
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()(
            "datenschutz",
            ctx,
            num_results=10,
            country="de",
            language="de",
        )

        payload = json.loads(raw)
        assert payload["results"] == []

        kwargs = mock_search.await_args.kwargs
        assert kwargs["country"] == "de"
        assert kwargs["language"] == "de"

    async def test_does_not_invoke_ingestion_pipeline(self, mocker) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        # Spy on the ingestion dispatch — search_web must NEVER call it.
        mock_ingestion = mocker.patch(
            "tree.mcp.tools.dispatch_online_pipeline", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        await _get_tool_callable()("hello", ctx)

        mock_ingestion.assert_not_awaited()

    async def test_does_not_touch_lifespan_context(self, mocker) -> None:
        """The SERP client doesn't need MongoDB/LLM/embedder; the tool must not access them."""

        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = MagicMock()
        # Force AttributeError if the tool accesses lifespan_context.
        type(ctx).lifespan_context = property(
            lambda self: (_ for _ in ()).throw(
                AssertionError("search_web must not read lifespan_context")
            )
        )

        raw = await _get_tool_callable()("hello", ctx)

        # Assert — if the tool accessed lifespan_context the property raises.
        json.loads(raw)

    async def test_empty_query_returns_invalid_input_error(self, mocker) -> None:
        # Arrange — mimic web_serp's behavior: ValueError on empty query.
        mock_search = AsyncMock(side_effect=ValueError("query must not be empty"))
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("", ctx)

        payload = json.loads(raw)
        assert payload["error_type"] == "invalid_input"
        assert payload["retryable"] is False
        assert "empty" in payload["message"].lower()

    async def test_configuration_error_is_serialized(self, mocker) -> None:
        mock_search = AsyncMock(
            side_effect=BrightDataConfigurationError("BRIGHTDATA_SERP_ZONE is not set")
        )
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("anything", ctx)

        payload = json.loads(raw)
        assert payload["error_type"] == "configuration_error"
        assert payload["retryable"] is False
        assert "BRIGHTDATA_SERP_ZONE" in payload["message"]

    async def test_request_error_is_serialized_as_fetch_failed(self, mocker) -> None:
        mock_search = AsyncMock(
            side_effect=BrightDataRequestError(
                "Bright Data SERP API returned HTTP 503: upstream timeout"
            )
        )
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("anything", ctx)

        payload = json.loads(raw)
        assert payload["error_type"] == "fetch_failed"
        assert payload["retryable"] is True
        assert "503" in payload["message"]

    async def test_cooldown_error_is_a_retryable_fetch_failed(self, mocker) -> None:
        cooldown = (
            "This query recently failed and cannot be attempted at this time. "
            "Please try again later, after a minimum of 15 seconds."
        )
        mock_search = AsyncMock(side_effect=BrightDataCooldownError(cooldown))
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("prefect horizon fastmcp", ctx)

        payload = json.loads(raw)
        assert payload == {
            "error_type": "fetch_failed",
            "retryable": True,
            "message": (
                "Bright Data SERP is cooling down this query — retry in 15 s or "
                f"more: {cooldown}"
            ),
        }

    async def test_schema_has_no_engine_parameter(self) -> None:
        from tree.mcp.server import mcp

        tool = await mcp.get_tool("search_web")

        assert set(tool.parameters["properties"]) == {
            "query",
            "num_results",
            "country",
            "language",
            "ingest",
            "ingest_top_k",
            "ingest_urls",
        }

    async def test_http_status_error_is_serialized(self, mocker) -> None:
        request = httpx.Request("POST", "https://api.brightdata.com/request")
        response = httpx.Response(status_code=500, request=request)
        mock_search = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "boom", request=request, response=response
            )
        )
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("anything", ctx)

        payload = json.loads(raw)
        assert payload["error_type"] == "http_error"
        # 5xx is the upstream having a bad day — the same call is worth retrying.
        assert payload["retryable"] is True
        assert "500" in payload["message"]

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectError("connection refused"),
            httpx.TimeoutException("timed out"),
        ],
        ids=["connect-error", "timeout"],
    )
    async def test_network_errors_are_serialized(self, mocker, exc: Exception) -> None:
        mock_search = AsyncMock(side_effect=exc)
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("anything", ctx)

        payload = json.loads(raw)
        assert payload["error_type"] == "network_error"
        assert payload["retryable"] is True
        assert payload["message"]

    async def test_network_error_with_empty_message_names_the_exception(
        self, mocker
    ) -> None:
        # httpx raises bare timeouts (``str(exc) == ""``) — the message must not
        # end in a dangling colon.
        mocker.patch(
            "tree.mcp.tools.web_search",
            AsyncMock(side_effect=httpx.ReadTimeout("")),
        )

        raw = await _get_tool_callable()("anything", _make_ctx())

        payload = json.loads(raw)
        assert payload["error_type"] == "network_error"
        assert payload["message"] == (
            "Could not reach Bright Data SERP API: ReadTimeout"
        )


# ---------------------------------------------------------------------------
# MCP tool tests — optional ingestion path (`ingest=True`).
# ---------------------------------------------------------------------------


class TestSearchWebIngestPath:
    """Cover the opt-in ingest path added in #008."""

    async def test_default_does_not_emit_ingest_field_or_call_trigger(
        self, mocker
    ) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()("k graphs", ctx)

        payload = json.loads(raw)
        assert "ingest" not in payload
        mock_trigger.assert_not_awaited()

    async def test_ingest_true_fires_deployment_with_all_urls(self, mocker) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = AsyncMock(
            return_value={
                "flow_run_id": "fr-1",
                "tracking_url": "http://127.0.0.1:4200/runs/flow-run/fr-1",
            }
        )
        mocker.patch("tree.mcp.tools._trigger_url_batch_ingest", mock_trigger)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("k graphs", ctx, ingest=True)

        payload = json.loads(raw)
        assert payload["ingest"]["triggered"] is True
        assert payload["ingest"]["flow_run_id"] == "fr-1"
        assert payload["ingest"]["tracking_url"].startswith("http")
        assert payload["ingest"]["urls"] == [
            "https://example.com/kg",
            "https://example.com/graphdb",
        ]
        mock_trigger.assert_awaited_once_with(
            ["https://example.com/kg", "https://example.com/graphdb"], _USER_ID
        )

    async def test_ingest_top_k_truncates_to_first_k_urls(self, mocker) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = AsyncMock(
            return_value={
                "flow_run_id": "fr-2",
                "tracking_url": "http://x/runs/flow-run/fr-2",
            }
        )
        mocker.patch("tree.mcp.tools._trigger_url_batch_ingest", mock_trigger)
        ctx = _make_ctx()

        raw = await _get_tool_callable()("k graphs", ctx, ingest=True, ingest_top_k=1)

        payload = json.loads(raw)
        assert payload["ingest"]["urls"] == ["https://example.com/kg"]
        mock_trigger.assert_awaited_once_with(["https://example.com/kg"], _USER_ID)

    async def test_ingest_urls_overrides_ingest_top_k_and_serp(self, mocker) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = AsyncMock(
            return_value={
                "flow_run_id": "fr-3",
                "tracking_url": "http://x/runs/flow-run/fr-3",
            }
        )
        mocker.patch("tree.mcp.tools._trigger_url_batch_ingest", mock_trigger)
        ctx = _make_ctx()
        custom_urls = ["https://custom-a", "https://custom-b"]

        raw = await _get_tool_callable()(
            "k graphs",
            ctx,
            ingest=True,
            ingest_top_k=99,  # Should be ignored.
            ingest_urls=custom_urls,
        )

        payload = json.loads(raw)
        assert payload["ingest"]["urls"] == custom_urls
        mock_trigger.assert_awaited_once_with(custom_urls, _USER_ID)

    async def test_ingest_false_with_top_k_returns_invalid_input(self, mocker) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()("k graphs", ctx, ingest=False, ingest_top_k=3)

        payload = json.loads(raw)
        assert payload["error_type"] == "invalid_input"
        assert "ingest=false" in payload["message"].lower()
        mock_trigger.assert_not_awaited()
        # SERP call should also be skipped — fail fast on misuse.
        mock_search.assert_not_awaited()

    async def test_ingest_false_with_urls_returns_invalid_input(self, mocker) -> None:
        mock_trigger = mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()(
            "k graphs", ctx, ingest=False, ingest_urls=["https://a"]
        )

        payload = json.loads(raw)
        assert payload["error_type"] == "invalid_input"
        mock_trigger.assert_not_awaited()

    async def test_ingest_true_with_explicit_empty_urls_returns_invalid_input(
        self, mocker
    ) -> None:
        mock_trigger = mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()("k graphs", ctx, ingest=True, ingest_urls=[])

        payload = json.loads(raw)
        assert payload["error_type"] == "invalid_input"
        assert "ingest_urls is empty" in payload["message"]
        mock_trigger.assert_not_awaited()

    async def test_ingest_true_with_empty_serp_results_does_not_fire(
        self, mocker
    ) -> None:
        """Empty SERP + ingest=True → search succeeds, ingest is a no-op."""

        mock_search = AsyncMock(return_value=[])
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()("zzz", ctx, ingest=True)

        payload = json.loads(raw)
        assert payload["results"] == []
        assert payload["ingest"]["triggered"] is False
        assert payload["ingest"]["urls"] == []
        # Detail should NOT pretend SERP failed when SERP wasn't even
        # consulted with this code path; the wording is generic.
        assert "empty SERP" not in payload["ingest"]["detail"]
        mock_trigger.assert_not_awaited()

    @pytest.mark.parametrize("bad_top_k", [0, -1, -5])
    async def test_ingest_top_k_below_one_returns_invalid_input(
        self, mocker, bad_top_k: int
    ) -> None:
        """``ingest_top_k <= 0`` is a user error; reject before SERP call."""

        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mock_trigger = mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest", new_callable=AsyncMock
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()(
            "k graphs", ctx, ingest=True, ingest_top_k=bad_top_k
        )

        payload = json.loads(raw)
        assert payload["error_type"] == "invalid_input"
        assert "ingest_top_k" in payload["message"]
        # Don't burn a SERP credit on a misuse.
        mock_search.assert_not_awaited()
        mock_trigger.assert_not_awaited()

    async def test_trigger_failure_degrades_to_search_only_payload(
        self, mocker
    ) -> None:
        """If Prefect lookup raises, return SERP results with `triggered=false`."""

        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("tree.mcp.tools.web_search", mock_search)
        mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest",
            AsyncMock(side_effect=RuntimeError("deployment not found")),
        )
        ctx = _make_ctx()

        raw = await _get_tool_callable()("k graphs", ctx, ingest=True)

        payload = json.loads(raw)
        assert len(payload["results"]) == 2  # SERP results preserved.
        assert payload["ingest"]["triggered"] is False
        assert "deployment not found" in payload["ingest"]["error"]
        assert "flow_run_id" not in payload["ingest"]

    async def test_trigger_failure_without_a_message_names_the_exception(
        self, mocker
    ) -> None:
        mocker.patch(
            "tree.mcp.tools.web_search", AsyncMock(return_value=_sample_results())
        )
        mocker.patch(
            "tree.mcp.tools._trigger_url_batch_ingest",
            AsyncMock(side_effect=httpx.ReadTimeout("")),
        )

        raw = await _get_tool_callable()("k graphs", _make_ctx(), ingest=True)

        assert json.loads(raw)["ingest"]["error"] == "ReadTimeout"


# ---------------------------------------------------------------------------
# CLI tests — exercise scripts/search_web.py wiring with the SERP call mocked.
# ---------------------------------------------------------------------------


@pytest.fixture
def cli_main():
    """Import the CLI command lazily so mocks above don't bleed into module load."""

    import scripts.search_web as cli_module

    return cli_module.main


@pytest.fixture
def mock_resolve_user(mocker) -> AsyncMock:
    """Stub Mongo init + tenant resolution (an external boundary)."""

    return mocker.patch(
        "scripts.search_web.connect_and_resolve_user",
        new_callable=AsyncMock,
        return_value=_USER_ID,
    )


class TestSearchWebCli:
    def test_help_lists_all_options(self, cli_main) -> None:
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--help"])

        assert result.exit_code == 0
        for opt in (
            "--query",
            "--num-results",
            "--country",
            "--language",
            "--ingest",
            "--ingest-top-k",
            "--ingest-urls",
            "--user-id",
            "--user-identifier",
        ):
            assert opt in result.output

    def test_runs_search_and_exits_zero_on_success(self, mocker, cli_main) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            ["--query", "knowledge graphs", "--num-results", "5"],
        )

        assert result.exit_code == 0, result.output
        mock_search.assert_awaited_once()
        kwargs = mock_search.await_args.kwargs
        assert "engine" not in kwargs
        assert kwargs["num_results"] == 5
        assert kwargs["country"] is None
        assert kwargs["language"] is None

    def test_passes_locale_options(self, mocker, cli_main) -> None:
        mock_search = AsyncMock(return_value=[])
        mocker.patch("scripts.search_web.web_search", mock_search)
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            [
                "--query",
                "datenschutz",
                "--country",
                "de",
                "--language",
                "de-DE",
            ],
        )

        assert result.exit_code == 0, result.output
        kwargs = mock_search.await_args.kwargs
        assert kwargs["country"] == "de"
        assert kwargs["language"] == "de-DE"

    def test_engine_is_an_unknown_option(self, mocker, cli_main) -> None:
        # Bing only (ADR-013 §1): a stale ``--engine`` is a usage error, and
        # the search is never run.
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--query", "x", "--engine", "google"])

        assert result.exit_code == 2
        assert "No such option: --engine" in result.output
        mock_search.assert_not_awaited()

    def test_printed_payload_has_no_engine_key(self, mocker, cli_main) -> None:
        mocker.patch(
            "scripts.search_web.web_search",
            AsyncMock(return_value=_sample_results()),
        )
        log_info = mocker.patch("scripts.search_web.logger.info")
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--query", "knowledge graphs"])

        assert result.exit_code == 0, result.output
        payload = json.loads(log_info.call_args_list[-1].args[1])
        assert set(payload) == {"query", "results"}

    def test_empty_query_exits_one(self, mocker, cli_main) -> None:
        # Arrange — let web_search raise the ValueError that the real client raises.
        mock_search = AsyncMock(side_effect=ValueError("query must not be empty"))
        mocker.patch("scripts.search_web.web_search", mock_search)
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--query", ""])

        assert result.exit_code == 1

    def test_configuration_error_exits_one(self, mocker, cli_main) -> None:
        mock_search = AsyncMock(
            side_effect=BrightDataConfigurationError("BRIGHTDATA_SERP_ZONE is not set")
        )
        mocker.patch("scripts.search_web.web_search", mock_search)
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--query", "anything"])

        assert result.exit_code == 1

    def test_request_error_exits_one(self, mocker, cli_main) -> None:
        mock_search = AsyncMock(
            side_effect=BrightDataRequestError("HTTP 503: upstream")
        )
        mocker.patch("scripts.search_web.web_search", mock_search)
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--query", "anything"])

        assert result.exit_code == 1

    @pytest.mark.parametrize(
        "network_error, expected_log",
        [
            (httpx.ReadTimeout("timed out"), "SERP request timed out: timed out"),
            (httpx.ReadTimeout(""), "SERP request timed out: ReadTimeout"),
            (
                httpx.ConnectError("connection refused"),
                "SERP request could not connect: connection refused",
            ),
            (
                BrightDataCooldownError("This query recently failed"),
                "SERP request failed: This query recently failed",
            ),
        ],
    )
    def test_network_errors_exit_one_without_a_traceback(
        self,
        mocker,
        cli_main,
        network_error: Exception,
        expected_log: str,
    ) -> None:
        mocker.patch(
            "scripts.search_web.web_search", AsyncMock(side_effect=network_error)
        )
        log_error = mocker.patch("scripts.search_web.logger.error")
        runner = CliRunner()

        result = runner.invoke(cli_main, ["--query", "anything"])

        assert result.exit_code == 1
        # A clean exit: SystemExit(1), not the network exception escaping.
        assert isinstance(result.exception, SystemExit)
        assert "Traceback" not in result.output
        logged = log_error.call_args.args[0] % log_error.call_args.args[1:]
        assert logged == expected_log

    def test_missing_query_argument_exits_nonzero(self, cli_main) -> None:
        # Arrange — Click rejects missing required option with exit code 2.
        runner = CliRunner()

        result = runner.invoke(cli_main, [])

        assert result.exit_code != 0

    def test_ingest_flag_fires_trigger_with_top_k(
        self, mocker, cli_main, mock_resolve_user
    ) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        mock_trigger = AsyncMock(
            return_value={
                "flow_run_id": "fr-cli",
                "tracking_url": "http://127.0.0.1:4200/runs/flow-run/fr-cli",
            }
        )
        mocker.patch("scripts.search_web.trigger_url_batch_ingest", mock_trigger)
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            [
                "--query",
                "k graphs",
                "--ingest",
                "--ingest-top-k",
                "1",
            ],
        )

        assert result.exit_code == 0, result.output
        mock_trigger.assert_awaited_once_with(["https://example.com/kg"], _USER_ID)

    def test_ingest_urls_overrides_top_k(
        self, mocker, cli_main, mock_resolve_user
    ) -> None:
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        mock_trigger = AsyncMock(
            return_value={
                "flow_run_id": "fr-cli",
                "tracking_url": "http://x/runs/flow-run/fr-cli",
            }
        )
        mocker.patch("scripts.search_web.trigger_url_batch_ingest", mock_trigger)
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            [
                "--query",
                "k graphs",
                "--ingest",
                "--ingest-top-k",
                "99",
                "--ingest-urls",
                "https://a, https://b",
            ],
        )

        assert result.exit_code == 0, result.output
        mock_trigger.assert_awaited_once_with(["https://a", "https://b"], _USER_ID)

    def test_ingest_top_k_without_ingest_flag_exits_one(self, mocker, cli_main) -> None:
        # Arrange — search must NOT be called when validation fails.
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        mock_trigger = mocker.patch(
            "scripts.search_web.trigger_url_batch_ingest", new_callable=AsyncMock
        )
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            ["--query", "k graphs", "--ingest-top-k", "1"],
        )

        assert result.exit_code == 1
        mock_trigger.assert_not_awaited()
        mock_search.assert_not_awaited()

    @pytest.mark.parametrize("bad_top_k", ["0", "-1"])
    def test_ingest_top_k_below_one_exits_one(
        self, mocker, cli_main, bad_top_k: str
    ) -> None:
        """``--ingest-top-k 0`` (or negative) is a user error."""

        # Arrange — search/trigger must not run when validation fails.
        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        mock_trigger = mocker.patch(
            "scripts.search_web.trigger_url_batch_ingest", new_callable=AsyncMock
        )
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            ["--query", "k graphs", "--ingest", "--ingest-top-k", bad_top_k],
        )

        assert result.exit_code == 1
        mock_trigger.assert_not_awaited()
        mock_search.assert_not_awaited()

    def test_ingest_trigger_failure_still_exits_zero(
        self, mocker, cli_main, mock_resolve_user
    ) -> None:
        """Search succeeded; ingestion is best-effort — never fail the CLI for it."""

        mock_search = AsyncMock(return_value=_sample_results())
        mocker.patch("scripts.search_web.web_search", mock_search)
        mocker.patch(
            "scripts.search_web.trigger_url_batch_ingest",
            AsyncMock(side_effect=RuntimeError("workflows not served")),
        )
        runner = CliRunner()

        result = runner.invoke(
            cli_main,
            ["--query", "k graphs", "--ingest"],
        )

        assert result.exit_code == 0, result.output

    @pytest.mark.parametrize(
        "flags, expected",
        [
            ([], (None, None)),
            (["--user-id", str(_USER_ID)], (str(_USER_ID), None)),
            (["--user-identifier", "a@b.example"], (None, "a@b.example")),
        ],
    )
    def test_ingest_resolves_the_target_user(
        self,
        mocker,
        cli_main,
        mock_resolve_user,
        flags: list[str],
        expected: tuple[str | None, str | None],
    ) -> None:
        mocker.patch(
            "scripts.search_web.web_search", AsyncMock(return_value=_sample_results())
        )
        mocker.patch(
            "scripts.search_web.trigger_url_batch_ingest",
            AsyncMock(return_value={"flow_run_id": "fr", "tracking_url": None}),
        )

        result = CliRunner().invoke(cli_main, ["--query", "x", "--ingest", *flags])

        assert result.exit_code == 0, result.output
        mock_resolve_user.assert_awaited_once_with(*expected)

    def test_unknown_user_exits_one_before_the_search(
        self, mocker, cli_main, mock_resolve_user
    ) -> None:
        mock_resolve_user.side_effect = ValueError("No user found")
        mock_search = mocker.patch(
            "scripts.search_web.web_search", new_callable=AsyncMock
        )

        result = CliRunner().invoke(cli_main, ["--query", "x", "--ingest"])

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        mock_search.assert_not_awaited()

    def test_plain_search_never_resolves_a_user(
        self, mocker, cli_main, mock_resolve_user
    ) -> None:
        mocker.patch(
            "scripts.search_web.web_search", AsyncMock(return_value=_sample_results())
        )

        result = CliRunner().invoke(cli_main, ["--query", "x"])

        assert result.exit_code == 0, result.output
        mock_resolve_user.assert_not_awaited()
