"""Unit tests for :mod:`tree.models.modal_server`: the URL lookup, the served
model discovery and the smoke test of each kind.

``modal.Server``, ``aiohttp.ClientSession`` and the health poller are faked.
"""

import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tests.unit.models.modal_fixtures import (
    EMBEDDING,
    LLM,
    PLAIN_EMBEDDING,
    THINKING_LLM,
    install_catalog,
)
from tree.config.app_config import app_config
from tree.models import modal_catalog
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_catalog import MODAL_SERVER_NAME
from tree.models.modal_server import (
    CHAT_SMOKE_MAX_TOKENS,
    chat_smoke_test,
    resolve_server_url,
    served_model_id,
    smoke_test,
)

_URL = "https://acme--model.modal.run"
_BEARER = "wk-1.ws-2"
_AUTH = {"Authorization": f"Bearer {_BEARER}"}
_SERVED = {"data": [{"id": "served/model"}]}


class _Http:
    """Answers each request with the next of ``answers`` and records it with
    the options of the session it was sent through."""

    def __init__(self) -> None:
        self.answers: list[tuple[int, dict[str, Any]] | Exception] = []
        self.calls: list[dict[str, Any]] = []

    def session(self, **options: Any) -> MagicMock:
        def _request(method: str) -> Any:
            def _send(url: str, **kwargs: Any) -> MagicMock:
                self.calls.append(
                    {"method": method, "url": url, "session": options, **kwargs}
                )
                answer = self.answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                status, payload = answer
                response = MagicMock(
                    status=status, json=AsyncMock(return_value=payload)
                )
                response.__aenter__.return_value = response
                return response

            return _send

        session = MagicMock(get=_request("GET"), post=_request("POST"))
        session.__aenter__.return_value = session
        return session

    @property
    def post(self) -> dict[str, Any]:
        (call,) = [call for call in self.calls if call["method"] == "POST"]
        return call


@pytest.fixture(autouse=True)
def http(mocker: MockerFixture) -> _Http:
    install_catalog(mocker)
    settings = modal_catalog.settings
    mocker.patch.object(settings, "modal_proxy_token_id", SecretStr("wk-1"))
    mocker.patch.object(settings, "modal_proxy_token_secret", SecretStr("ws-2"))
    recorder = _Http()
    mocker.patch.object(aiohttp, "ClientSession", recorder.session)
    return recorder


@pytest.fixture(autouse=True)
def modal_server(mocker: MockerFixture) -> MagicMock:
    """``modal.Server``, resolving every app to ``_URL``."""

    server_cls = mocker.patch("tree.models.modal_server.modal.Server")
    server_cls.from_name.return_value.get_url.aio = AsyncMock(return_value=_URL)
    return server_cls


@pytest.fixture(autouse=True)
def poll(mocker: MockerFixture) -> AsyncMock:
    return mocker.patch(
        "tree.models.modal_server.poll_health",
        new_callable=AsyncMock,
        return_value=113.0,
    )


class TestResolveServerUrl:
    @pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1/"])
    async def test_returns_the_root_url_of_the_models_app(
        self, modal_server: MagicMock, suffix: str
    ) -> None:
        """Callers append ``/health`` and ``/v1/...`` themselves."""

        get_url = modal_server.from_name.return_value.get_url
        get_url.aio.return_value = f"{_URL}{suffix}"

        assert await resolve_server_url(EMBEDDING) == _URL

        modal_server.from_name.assert_called_once_with(
            EMBEDDING.app_name, MODAL_SERVER_NAME
        )

    @pytest.mark.parametrize("lookup", [RuntimeError("not found"), [""]])
    async def test_an_undeployed_model_tells_the_operator_what_to_run(
        self, modal_server: MagicMock, lookup: Any
    ) -> None:
        modal_server.from_name.return_value.get_url.aio.side_effect = lookup

        with pytest.raises(
            ModelError, match=f"make memory-deploy-model MODEL={EMBEDDING.repo_id}"
        ):
            await resolve_server_url(EMBEDDING)


class TestServedModelId:
    async def test_returns_the_first_served_id(self, http: _Http) -> None:
        http.answers = [(200, _SERVED)]

        assert await served_model_id(_URL, _BEARER, "fallback") == "served/model"

        (call,) = http.calls
        assert call["url"] == f"{_URL}/v1/models"
        assert call["session"]["headers"] == _AUTH

    @pytest.mark.parametrize(
        "answer",
        [(200, {"data": []}), (500, {}), aiohttp.ClientError("reset")],
        ids=["empty-list", "500", "transport"],
    )
    async def test_a_failed_discovery_falls_back_to_the_default(
        self, http: _Http, answer: Any
    ) -> None:
        http.answers = [answer]

        assert await served_model_id(_URL, _BEARER, "fallback") == "fallback"


def _embeddings(*vectors: list[float]) -> tuple[int, dict[str, Any]]:
    return 200, {"data": [{"embedding": vector} for vector in vectors]}


_GOOD_VECTORS = _embeddings(
    [1.0, 0.0, 0.0, 0.0], [0.9, 0.4, 0.0, 0.0], [0.1, 1.0, 0.0, 0.0]
)


def _chat(content: Any, finish_reason: str = "stop", **message: Any) -> Any:
    message = {"role": "assistant", "content": content, **message}
    return 200, {"choices": [{"message": message, "finish_reason": finish_reason}]}


_GOOD_CHAT = _chat('{"city": "Tokyo", "population": 13960000}')

_KINDS = pytest.mark.parametrize(
    ("run", "model", "answer"),
    [
        (smoke_test, EMBEDDING.repo_id, _GOOD_VECTORS),
        (chat_smoke_test, LLM.repo_id, _GOOD_CHAT),
    ],
    ids=["embedding", "llm"],
)


@_KINDS
class TestBothSmokeTests:
    async def test_waits_out_the_cold_start_with_the_configured_budget(
        self, http: _Http, poll: AsyncMock, run: Any, model: str, answer: Any
    ) -> None:
        http.answers = [(200, _SERVED), answer, (401, {})] * 2

        report = await run(model)
        await run(model, deadline_s=1200.0)

        assert report.cold_start_seconds == 113.0
        assert report.served_model == "served/model"
        for call, deadline_s in zip(
            poll.await_args_list,
            [app_config.modal.warmup_deadline_s, 1200.0],
            strict=True,
        ):
            assert call.args == (f"{_URL}/health", _AUTH)
            assert call.kwargs == {"deadline_s": deadline_s}

    @pytest.mark.parametrize(
        "failure",
        [ModelError("HTTP 401"), ExtractionError("gave up", status_code=503)],
        ids=["configuration", "retryable"],
    )
    async def test_a_failed_poll_propagates_unchanged_and_requests_nothing(
        self,
        http: _Http,
        poll: AsyncMock,
        run: Any,
        model: str,
        answer: Any,
        failure: ModelError,
    ) -> None:
        poll.side_effect = failure

        with pytest.raises(ModelError) as exc_info:
            await run(model)

        assert exc_info.value is failure
        assert http.calls == []

    async def test_a_public_server_is_caught_by_a_token_less_probe(
        self, http: _Http, run: Any, model: str, answer: Any
    ) -> None:
        http.answers = [(200, _SERVED), answer, (200, {})]

        with pytest.raises(ModelError, match="the server is public"):
            await run(model)

        probe = http.calls[-1]
        assert probe["url"] == f"{_URL}/health"
        assert "headers" not in probe["session"]
        assert "headers" not in probe

    async def test_a_non_200_answer_is_retryable_and_carries_its_status(
        self, http: _Http, run: Any, model: str, answer: Any
    ) -> None:
        http.answers = [(200, _SERVED), (400, {})]

        with pytest.raises(ExtractionError) as exc_info:
            await run(model)

        assert exc_info.value.status_code == 400

    async def test_every_session_honours_the_proxy_environment(
        self, http: _Http, run: Any, model: str, answer: Any
    ) -> None:
        """aiohttp ignores ``HTTPS_PROXY`` unless ``trust_env=True``."""

        http.answers = [(200, _SERVED), answer, (401, {})]

        await run(model)

        assert [call["session"]["trust_env"] for call in http.calls] == [True] * 3

    async def test_the_token_is_never_logged(
        self,
        http: _Http,
        caplog: pytest.LogCaptureFixture,
        run: Any,
        model: str,
        answer: Any,
    ) -> None:
        http.answers = [(200, _SERVED), answer, (401, {})]

        with caplog.at_level(logging.DEBUG):
            await run(model)

        assert caplog.records
        assert "ws-2" not in caplog.text


async def test_a_smoke_test_refuses_a_model_of_the_other_kind(http: _Http) -> None:
    with pytest.raises(ModelError, match="is an LLM entry"):
        await smoke_test(LLM.repo_id)
    with pytest.raises(ModelError, match="is an embedding entry"):
        await chat_smoke_test(EMBEDDING.repo_id)

    assert http.calls == []


class TestEmbeddingSmokeTest:
    async def _run(
        self, http: _Http, vectors: Any, model: str = EMBEDDING.repo_id
    ) -> Any:
        http.answers = [(200, _SERVED), vectors, (401, {})]
        return await smoke_test(model)

    async def test_reports_the_wire_width_and_the_stored_width(
        self, http: _Http
    ) -> None:
        report = await self._run(http, _GOOD_VECTORS)

        assert (report.dimensions, report.truncated_dimensions) == (4, 2)
        assert report.cos_relevant > report.cos_unrelated

    async def test_a_model_that_cannot_truncate_has_no_stored_width(
        self, http: _Http
    ) -> None:
        vectors = _embeddings([1.0, 0.0, 0.0], [0.9, 0.4, 0.0], [0.1, 1.0, 0.0])

        report = await self._run(http, vectors, PLAIN_EMBEDDING.repo_id)

        assert (report.dimensions, report.truncated_dimensions) == (3, None)

    async def test_sends_the_prompted_inputs_the_client_would(
        self, http: _Http
    ) -> None:
        await self._run(http, _GOOD_VECTORS)

        assert http.post["url"] == f"{_URL}/v1/embeddings"
        assert http.post["session"]["headers"] == _AUTH
        body = http.post["json"]
        assert set(body) == {"model", "input", "encoding_format"}
        assert (body["model"], body["encoding_format"]) == ("served/model", "float")
        prefixes = [text.partition(": ")[0] for text in body["input"]]
        assert prefixes == ["Query", "Doc", "Doc"]

    @pytest.mark.parametrize(
        ("vectors", "message"),
        [
            (_embeddings(*[[1.0, 0.0]] * 3), "expected 4 dims, got 2"),
            (_embeddings(*[[1.0, 0.0, 0.0, 0.0]] * 2), "expected 3 embeddings, got 2"),
            (
                _embeddings(
                    [1.0, 0.0, 0.0, 0.0], [0.3, 0.9, 0.0, 0.0], [0.8, 0.6, 0.0, 0.0]
                ),
                "sanity check failed",
            ),
            (
                _embeddings(
                    [0.1, 0.0, 0.0, 0.99], [0.0, 0.01, 0.0, 1.0], [1.0, 0.0, 0.0, 0.0]
                ),
                "sanity@2 check failed",
            ),
        ],
        ids=["width", "count", "ranking", "ranking-after-truncation"],
    )
    async def test_unusable_vectors_fail(
        self, http: _Http, vectors: Any, message: str
    ) -> None:
        with pytest.raises(ModelError, match=message):
            await self._run(http, vectors)


class TestChatSmokeTest:
    async def _run(self, http: _Http, completion: Any, model: str = LLM.repo_id) -> Any:
        http.answers = [(200, _SERVED), completion, (401, {})]
        return await chat_smoke_test(model)

    @pytest.mark.parametrize(
        ("model", "knobs"),
        [
            (LLM.repo_id, {"max_tokens": CHAT_SMOKE_MAX_TOKENS}),
            (
                THINKING_LLM.repo_id,
                {
                    "max_tokens": 64,
                    "chat_template_kwargs": {"enable_thinking": False},
                },
            ),
        ],
        ids=["no-knobs", "both-knobs"],
    )
    async def test_sends_the_request_the_client_would(
        self, http: _Http, model: str, knobs: dict[str, Any]
    ) -> None:
        await self._run(http, _GOOD_CHAT, model)

        assert http.post["url"] == f"{_URL}/v1/chat/completions"
        assert http.post["session"]["headers"] == _AUTH
        assert http.post["timeout"].total == app_config.modal.request_timeout_s
        body = dict(http.post["json"])
        (message,) = body.pop("messages")
        assert message["role"] == "user"
        assert body == {
            "model": "served/model",
            "temperature": 0,
            "response_format": {"type": "json_object"},
            **knobs,
        }

    @pytest.mark.parametrize(
        ("content", "keys", "follows"),
        [
            ('{"city": "Tokyo", "population": 1}', ["city", "population"], True),
            ('{"city": "Tokyo"}', ["city"], False),
            (
                '{"city": "Tokyo", "population": 1, "x": 1}',
                ["city", "population", "x"],
                False,
            ),
            ('{"city": "Tokyo", "population": "many"}', ["city", "population"], False),
            ('{"city": "Tokyo", "population": true}', ["city", "population"], False),
            ('{"city": 1, "population": 1}', ["city", "population"], False),
        ],
        ids=["exact", "missing", "extra", "string", "bool", "city-type"],
    )
    async def test_the_prompts_shape_is_recorded_never_gated(
        self, http: _Http, content: str, keys: list[str], follows: bool
    ) -> None:
        """JSON mode promises an object, not its keys."""

        report = await self._run(http, _chat(content))

        assert report.keys == keys
        assert report.follows_prompt_schema is follows

    @pytest.mark.parametrize(
        ("completion", "message"),
        [
            (_chat("<think>Tokyo</think> Sure!"), "not valid JSON: '<think>"),
            (_chat('["Tokyo", 1]'), "not a JSON object"),
            ((200, {"choices": []}), "carried no content"),
            (_chat(None, "stop"), "finish_reason=stop.*empty message"),
            (
                _chat(None, "length", reasoning_content=["not", "text"]),
                "finish_reason=length.*empty message",
            ),
        ],
        ids=["prose", "list", "no-choice", "empty", "untyped-reasoning"],
    )
    async def test_a_completion_the_client_would_refuse_fails(
        self, http: _Http, completion: Any, message: str
    ) -> None:
        with pytest.raises(ModelError, match=message):
            await self._run(http, completion)

    async def test_a_spent_reasoning_budget_names_the_fix_never_the_reasoning(
        self, http: _Http, caplog: pytest.LogCaptureFixture
    ) -> None:
        reasoning = "the user's private content"
        completion = _chat(None, "length", reasoning_content=reasoning)

        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(ModelError, match="enable_thinking: false") as exc_info,
        ):
            await self._run(http, completion)

        assert f"{len(reasoning)} chars" in str(exc_info.value)
        assert reasoning not in str(exc_info.value)
        assert reasoning not in caplog.text

    async def test_a_hung_server_names_the_timeout_knob(self, http: _Http) -> None:
        """``str(TimeoutError())`` is empty."""

        with pytest.raises(ExtractionError, match="modal.request_timeout_s"):
            await self._run(http, TimeoutError())
