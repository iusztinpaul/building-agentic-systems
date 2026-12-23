import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from unittest.mock import MagicMock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr

import tree.observability as obs
from tree.config.app_config import LLMPrice, ObservabilityConfig, app_config

_HEADERS = {"opik_trace_id": "t1", "opik_parent_span_id": "s1"}


@pytest.fixture(autouse=True)
def _reset_configured_memo() -> Iterator[None]:
    """Each test starts as a fresh process, before Opik was configured."""

    obs._CONFIGURED = False
    yield
    obs._CONFIGURED = False


@pytest.fixture
def opik_sdk(mocker) -> MagicMock:
    """Every SDK call the seam makes, faked so nothing reaches the network."""

    sdk = mocker.patch.object(obs, "opik")
    sdk.context = mocker.patch.object(obs, "opik_context")
    sdk.track_genai = mocker.patch("opik.integrations.genai.track_genai")
    return sdk


@pytest.fixture
def with_key(mocker) -> None:
    mocker.patch.dict("os.environ", {"OPIK_TRACK_DISABLE": "false"})
    mocker.patch.object(obs.settings, "opik_api_key", SecretStr("test-key"))
    mocker.patch.object(obs.settings, "opik_workspace", "test-ws")
    mocker.patch.object(obs.settings, "opik_project_name", "tree-memory")


@pytest.mark.parametrize(
    ("api_key", "track_disable"),
    [
        pytest.param("", "false", id="no-key"),
        pytest.param("test-key", "true", id="kill-switch"),
    ],
)
async def test_nothing_reaches_opik_when_it_is_off(
    mocker, opik_sdk: MagicMock, api_key: str, track_disable: str
) -> None:
    mocker.patch.dict("os.environ", {"OPIK_TRACK_DISABLE": track_disable})
    mocker.patch.object(obs.settings, "opik_api_key", SecretStr(api_key))
    client = object()

    @obs.tracked_span("my-task")
    async def task(x: int) -> int:
        return x * 2

    obs.configure_opik()
    assert obs.track_genai_client(client) is client
    assert obs.get_distributed_trace_headers() is None
    assert await task(3) == 6
    obs.flush_opik()

    assert opik_sdk.mock_calls == []


@pytest.mark.usefixtures("with_key")
class TestWithAKey:
    def test_configure_sends_the_settings_once_per_process(
        self, opik_sdk: MagicMock
    ) -> None:
        obs.configure_opik()
        obs.configure_opik()

        opik_sdk.configure.assert_called_once_with(
            api_key="test-key",
            workspace="test-ws",
            project_name="tree-memory",
            use_local=False,
            force=True,
            automatic_approvals=True,
        )

    @pytest.mark.parametrize(
        "first_use",
        [
            lambda: obs.track_genai_client(object()),
            lambda: obs.record_embedding_usage(
                provider="voyage", model="m", total_tokens=10, total_cost=0.1
            ),
        ],
        ids=["genai-client", "embedding-usage"],
    )
    def test_the_first_use_in_a_process_configures_opik(
        self, opik_sdk: MagicMock, first_use: Callable[[], object]
    ) -> None:
        """Prefect runs each flow in a subprocess nobody configured."""

        first_use()

        opik_sdk.configure.assert_called_once()

    def test_the_genai_client_comes_back_wrapped(self, opik_sdk: MagicMock) -> None:
        client = object()

        wrapped = obs.track_genai_client(client)

        opik_sdk.track_genai.assert_called_once_with(client)
        assert wrapped is opik_sdk.track_genai.return_value

    def test_trace_headers_are_read_from_the_active_trace(
        self, opik_sdk: MagicMock
    ) -> None:
        opik_sdk.context.get_distributed_trace_headers.return_value = _HEADERS

        assert obs.get_distributed_trace_headers() == _HEADERS

    def test_flush_sends_the_batched_traces(self, opik_sdk: MagicMock) -> None:
        obs.flush_opik()

        opik_sdk.flush_tracker.assert_called_once()

    def test_an_opik_failure_never_reaches_the_caller(
        self, opik_sdk: MagicMock
    ) -> None:
        for sdk_call in (
            opik_sdk.configure,
            opik_sdk.track_genai,
            opik_sdk.start_as_current_span,
            opik_sdk.flush_tracker,
            opik_sdk.context.update_current_span,
            opik_sdk.context.update_current_trace,
            opik_sdk.context.get_distributed_trace_headers,
        ):
            sdk_call.side_effect = RuntimeError("opik is down")
        client = object()
        ran = False

        obs.configure_opik()
        with obs.span("x"):
            ran = True
        obs.update_current_span(provider="voyage", total_cost=0.1)
        obs.update_current_trace(thread_id="abc")
        obs.flush_opik()

        assert ran
        assert obs.track_genai_client(client) is client
        assert obs.get_distributed_trace_headers() is None

    async def test_a_tracked_task_joins_the_trace_of_its_caller(
        self, opik_sdk: MagicMock
    ) -> None:
        @obs.tracked_span("my-task", tags=["ingestion"])
        async def task(x: int, opik_trace_headers: dict | None = None) -> int:
            return x + 1

        assert await task(1, opik_trace_headers=_HEADERS) == 2

        kwargs = opik_sdk.start_as_current_span.call_args.kwargs
        assert kwargs["opik_distributed_trace_headers"] == _HEADERS
        assert kwargs["create_duplicate_root_span"] is False
        assert kwargs["tags"] == ["ingestion"]

    def test_a_span_without_headers_nests_in_process(self, opik_sdk: MagicMock) -> None:
        with obs.span("task-span"):
            pass

        kwargs = opik_sdk.start_as_current_span.call_args.kwargs
        assert "opik_distributed_trace_headers" not in kwargs

    def test_a_span_does_not_swallow_an_error_of_its_body(
        self, opik_sdk: MagicMock
    ) -> None:
        with pytest.raises(ValueError, match="boom"), obs.span("x"):
            raise ValueError("boom")


class TestLLMFallbackCost:
    def test_input_and_output_tokens_bill_at_their_own_price(self) -> None:
        config = ObservabilityConfig(
            llm_price_per_1m_tokens={"m": LLMPrice(input=0.5, output=4.0)}
        )

        assert config.llm_cost_for("m", 1_000_000, 500_000) == pytest.approx(2.5)

    def test_a_model_without_a_price_has_no_fallback_cost(self) -> None:
        config = ObservabilityConfig(
            llm_price_per_1m_tokens={"m": LLMPrice(input=0.5, output=4.0)}
        )

        assert config.llm_cost_for("other", 1_000_000, 1_000_000) is None


class TestEmbeddingCost:
    def test_the_price_is_per_million_tokens(self) -> None:
        config = ObservabilityConfig(embedding_price_per_1m_tokens={"m": 0.06})

        assert config.cost_for("m", 500_000) == pytest.approx(0.03)

    def test_an_unpriced_model_costs_nothing(self) -> None:
        config = ObservabilityConfig(embedding_price_per_1m_tokens={"m": 0.06})

        assert config.cost_for("self-hosted", 1_000_000) == 0.0

    @given(
        model=st.sampled_from(
            sorted(app_config.observability.embedding_price_per_1m_tokens)
        ),
        batches=st.lists(st.integers(1, 10**7), min_size=1, max_size=5),
    )
    def test_every_priced_model_costs_the_same_however_the_tokens_are_batched(
        self, model: str, batches: list[int]
    ) -> None:
        cost_for = app_config.observability.cost_for

        total = cost_for(model, sum(batches))

        assert total > 0
        assert sum(cost_for(model, tokens) for tokens in batches) == pytest.approx(
            total
        )


@pytest.mark.parametrize(
    ("api_key", "expected"),
    [("", "False"), ("fake-key", "True")],
    ids=["no-key-disables-tracing", "key-keeps-tracing"],
)
def test_importing_the_seam_turns_sdk_tracing_off_only_without_a_key(
    api_key: str, expected: str
) -> None:
    """Otherwise a bare ``opik.track`` ships traces the backend rejects."""

    env = {k: v for k, v in os.environ.items() if not k.startswith("OPIK_")}
    env["OPIK_API_KEY"] = api_key

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import tree.observability, opik; print(opik.is_tracing_active())",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip().splitlines()[-1] == expected
