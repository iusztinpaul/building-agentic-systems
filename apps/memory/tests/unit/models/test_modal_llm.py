"""Unit tests for :mod:`tree.models.modal_llm`.

The REAL ``AsyncOpenAI`` runs over an in-process transport, and the three
server helpers of the warm body are faked. Cold-start mechanics belong to the
gate (``test_modal_warmup.py``).
"""

import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pytest_mock import MockerFixture

from tests.unit.models.modal_fixtures import (
    LLM,
    THINKING_LLM,
    WireStub,
    install_catalog,
    patch_server,
    patch_wire,
)
from tree.config.app_config import app_config
from tree.models import modal_llm
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_llm import ModalLLM

_URL = "https://acme--llm.modal.run"
_BEARER = "wk-1.ws-2"


def _completion(
    content: str | None, finish_reason: str = "stop", **message: Any
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "served/stub",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, **message},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
    }


@pytest.fixture(autouse=True)
def server(mocker: MockerFixture) -> SimpleNamespace:
    install_catalog(mocker)
    return patch_server(mocker, modal_llm, url=_URL, served_model="served/llm")


@pytest.fixture(autouse=True)
def wire(mocker: MockerFixture) -> WireStub:
    return patch_wire(mocker, modal_llm, lambda _: _completion('{"a": 1}'))


def _model(repo_id: str = LLM.repo_id, **kwargs: Any) -> ModalLLM:
    return ModalLLM(proxy_token=_BEARER, model=repo_id, **kwargs)


def test_an_empty_proxy_token_is_refused() -> None:
    with pytest.raises(ModelError, match="MODAL_PROXY_TOKEN_ID"):
        ModalLLM(proxy_token="", model=LLM.repo_id)


class TestWarm:
    async def test_the_first_call_warms_once_through_proxy_auth(
        self, server: SimpleNamespace
    ) -> None:
        model = _model(warmup_deadline_s=42.0)

        await model.ensure_warm()
        await model.generate_json("hi")
        await model.generate_json("again")

        server.resolve.assert_awaited_once_with(LLM)
        server.poll.assert_awaited_once_with(
            f"{_URL}/health", {"Authorization": f"Bearer {_BEARER}"}, deadline_s=42.0
        )
        server.served.assert_awaited_once_with(_URL, _BEARER, default=LLM.repo_id)

    async def test_the_deadline_defaults_to_the_configured_budget(
        self, server: SimpleNamespace
    ) -> None:
        await _model().ensure_warm()

        deadline = server.poll.await_args.kwargs["deadline_s"]
        assert deadline == app_config.modal.warmup_deadline_s

    @pytest.mark.parametrize(
        "failure",
        [ModelError("HTTP 401"), ExtractionError("gave up", status_code=503)],
        ids=["configuration", "retryable"],
    )
    async def test_a_warm_failure_propagates_unchanged_and_prompts_nothing(
        self, server: SimpleNamespace, wire: WireStub, failure: ModelError
    ) -> None:
        server.poll.side_effect = failure

        with pytest.raises(ModelError) as exc_info:
            await _model().generate_json("hi")

        assert exc_info.value is failure
        assert wire.requests == []

    async def test_a_cold_answer_re_warms_once_and_retries_on_the_new_client(
        self, server: SimpleNamespace, wire: WireStub
    ) -> None:
        model = _model()
        await model.ensure_warm()
        server.served.return_value = "served/after-rewarm"
        wire.failures = [503]

        assert await model.generate_json("hi") == {"a": 1}

        assert server.poll.await_count == 2
        assert len(wire.clients) == 2
        assert [body["model"] for body in wire.bodies] == [
            "served/llm",
            "served/after-rewarm",
        ]

    def test_the_warm_key_identifies_the_server(self) -> None:
        assert _model().warm_key == _model().warm_key
        assert _model().warm_key != _model(THINKING_LLM.repo_id).warm_key


class TestRequest:
    async def test_what_reaches_the_wire(self, wire: WireStub) -> None:
        result = await _model().generate_json("extract this", system="be terse")

        assert result == {"a": 1}
        (request,) = wire.requests
        assert str(request.url) == f"{_URL}/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {_BEARER}"
        assert wire.bodies == [
            {
                "model": "served/llm",
                "messages": [
                    {"role": "system", "content": "be terse"},
                    {"role": "user", "content": "extract this"},
                ],
                "temperature": 0,
                "response_format": {"type": "json_object"},
            }
        ]

    @pytest.mark.parametrize("system", [None, ""])
    async def test_no_system_prompt_adds_no_message(
        self, wire: WireStub, system: str | None
    ) -> None:
        await _model().generate_json("hi", system=system)

        assert wire.bodies[0]["messages"] == [{"role": "user", "content": "hi"}]

    async def test_the_entrys_knobs_travel_at_the_top_level(
        self, wire: WireStub
    ) -> None:
        """SGLang silently ignores a nested ``chat_template_kwargs``."""

        await _model(THINKING_LLM.repo_id).generate_json("hi")

        body = wire.bodies[0]
        assert body["max_tokens"] == THINKING_LLM.max_tokens
        assert body["chat_template_kwargs"] == THINKING_LLM.chat_template_kwargs
        assert "extra_body" not in body

    @pytest.mark.parametrize("prompt", ["", "\n\t "])
    async def test_an_empty_prompt_wakes_nothing(
        self, server: SimpleNamespace, wire: WireStub, prompt: str
    ) -> None:
        with pytest.raises(ExtractionError, match="empty prompt"):
            await _model().generate_json(prompt)

        server.resolve.assert_not_awaited()
        server.poll.assert_not_awaited()
        assert wire.requests == []


class TestUnusableAnswers:
    @pytest.mark.parametrize(
        ("content", "message"),
        [
            (None, "empty response"),
            ("", "empty response"),
            ("Sure! Here is the JSON", "invalid JSON: Sure!"),
            ("[1, 2]", "not an object"),
            ('"nope"', "not an object"),
        ],
    )
    async def test_an_answer_that_is_not_a_json_object_raises(
        self, wire: WireStub, content: str | None, message: str
    ) -> None:
        wire.respond = lambda _: _completion(content)

        with pytest.raises(ExtractionError, match=message):
            await _model().generate_json("hi")

    async def test_an_empty_answer_reports_the_reasoning_length_never_its_text(
        self, wire: WireStub, caplog: pytest.LogCaptureFixture
    ) -> None:
        reasoning = "the user's private content"
        wire.respond = lambda _: _completion(
            None, "length", reasoning_content=reasoning
        )

        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(ExtractionError, match="finish_reason=length") as exc_info,
        ):
            await _model().generate_json("hi")

        assert f"{len(reasoning)} chars" in str(exc_info.value)
        assert reasoning not in str(exc_info.value)
        assert reasoning not in caplog.text


class TestFailures:
    @pytest.mark.parametrize("status", [400, 401, 429])
    async def test_a_4xx_is_carried_and_never_re_warms(
        self, server: SimpleNamespace, wire: WireStub, status: int
    ) -> None:
        wire.failures = [status]

        with pytest.raises(ExtractionError) as exc_info:
            await _model().generate_json("hi")

        assert exc_info.value.status_code == status
        assert len(wire.requests) == 1
        assert server.poll.await_count == 1

    async def test_a_server_that_stays_cold_surfaces_its_5xx(
        self, wire: WireStub
    ) -> None:
        wire.failures = [503, 503]

        with pytest.raises(ExtractionError) as exc_info:
            await _model().generate_json("hi")

        assert exc_info.value.status_code == 503

    async def test_a_timeout_is_sent_once_and_names_the_knob(
        self, mocker: MockerFixture, server: SimpleNamespace, wire: WireStub
    ) -> None:
        mocker.patch.object(app_config.modal, "request_timeout_s", 45.0)
        wire.failures = [httpx.ReadTimeout("timed out")]

        with pytest.raises(
            ExtractionError, match="45s.*TREE_MODAL__REQUEST_TIMEOUT_S"
        ) as exc_info:
            await _model().generate_json("hi")

        assert exc_info.value.status_code is None
        assert wire.clients[0].timeout == 45.0
        assert len(wire.requests) == 1
        assert server.poll.await_count == 1

    async def test_the_token_never_reaches_a_log_line_or_an_error(
        self, wire: WireStub, caplog: pytest.LogCaptureFixture
    ) -> None:
        model = _model()

        with caplog.at_level(logging.DEBUG):
            await model.generate_json("hi", system="be terse")
            wire.failures = [503, 503]
            with pytest.raises(ExtractionError) as exc_info:
                await model.generate_json("again")

        assert caplog.records
        assert "ws-2" not in caplog.text
        assert "ws-2" not in str(exc_info.value)


class TestUsage:
    async def test_tokens_are_recorded_for_free_under_the_repo_id(
        self, mocker: MockerFixture
    ) -> None:
        """The served id is an accident of the recipe; cost tables know the
        repo id."""

        record = mocker.patch.object(modal_llm, "update_current_span")

        await _model().generate_json("hi")

        record.assert_called_once_with(
            provider="modal",
            model=LLM.repo_id,
            total_cost=0.0,
            usage={"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
        )

    async def test_a_response_without_usage_records_no_token_counts(
        self, mocker: MockerFixture, wire: WireStub
    ) -> None:
        """Three zeroes would read as "free" instead of "unknown"."""

        record = mocker.patch.object(modal_llm, "update_current_span")
        body = _completion('{"a": 1}')
        del body["usage"]
        wire.respond = lambda _: body

        await _model().generate_json("hi")

        assert "usage" not in record.call_args.kwargs

    async def test_a_recording_failure_does_not_break_the_call(
        self, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(
            modal_llm, "update_current_span", side_effect=RuntimeError("opik down")
        )

        assert await _model().generate_json("hi") == {"a": 1}
