import asyncio
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import PropertyMock

import pytest
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tree.data.youtube.gemini_transcript_fetcher import GeminiTranscriptFetcher

_MODULE = "tree.data.youtube.gemini_transcript_fetcher"
_IDS = ["eYaWxljC4sA", "AAAaaaBBBcc", "CCCdddEEEff"]


def _interaction(
    output_text: str = json.dumps({"transcript": "hello\nworld"}),
    *,
    status: str = "completed",
) -> SimpleNamespace:
    return SimpleNamespace(
        status=status,
        output_text=output_text,
        errors=None,
        model="gemini-model",
        usage=SimpleNamespace(
            total_input_tokens=1,
            total_tool_use_tokens=20,
            total_output_tokens=300,
            total_thought_tokens=4000,
            total_tokens=4321,
        ),
    )


def _serve(mocker: MockerFixture, answer: Callable[[str], Any]) -> list[dict[str, Any]]:
    """Answer each ``interactions.create`` from its video URL; return the calls."""

    calls: list[dict[str, Any]] = []

    async def _create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return answer(kwargs["input"][0]["uri"])

    client = SimpleNamespace(
        aio=SimpleNamespace(interactions=SimpleNamespace(create=_create))
    )
    mocker.patch(f"{_MODULE}.genai.Client", return_value=client)
    return calls


def _fetcher(**kwargs: Any) -> GeminiTranscriptFetcher:
    return GeminiTranscriptFetcher(api_key=SecretStr("key"), **kwargs)


def test_a_missing_api_key_raises(mocker: MockerFixture) -> None:
    mocker.patch(f"{_MODULE}.settings", SimpleNamespace(google_api_key=SecretStr("")))

    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        GeminiTranscriptFetcher()


async def test_transcribes_the_canonical_video_without_storing_it(
    mocker: MockerFixture,
) -> None:
    """``static`` pins the cheaper sampling; the schema keeps model notes out."""

    calls = _serve(mocker, lambda _: _interaction())

    [transcript] = await _fetcher().fetch_many([f"https://youtu.be/{_IDS[0]}"])

    assert transcript is not None
    assert transcript.metadata.video_id == _IDS[0]
    assert transcript.plain_text == "hello\nworld"
    assert [segment.text for segment in transcript.segments] == ["hello\nworld"]
    [call] = calls
    assert call["store"] is False
    assert call["response_format"]["required"] == ["transcript"]
    assert call["input"][0] == {
        "type": "video",
        "uri": f"https://www.youtube.com/watch?v={_IDS[0]}",
        "processing": "static",
    }


async def test_one_failing_video_leaves_the_others_in_order(
    mocker: MockerFixture,
) -> None:
    def _answer(uri: str) -> SimpleNamespace:
        if _IDS[1] in uri:
            raise RuntimeError("rate limited")
        return _interaction(json.dumps({"transcript": uri[-11:]}))

    calls = _serve(mocker, _answer)

    results = await _fetcher().fetch_many([*_IDS, "not-a-youtube-url"])

    assert [r and r.plain_text for r in results] == [_IDS[0], None, _IDS[2], None]
    assert len(calls) == 3


@pytest.mark.parametrize(
    "interaction",
    [
        _interaction(json.dumps({"transcript": ""})),
        _interaction(json.dumps({"transcript": "  \n\t"})),
        _interaction("thought\nLet's see:\n00:01 hello"),
        _interaction('{"text": "hello"}'),
        _interaction(status="failed"),
    ],
    ids=["empty", "whitespace", "leaked-notes", "wrong-field", "incomplete"],
)
async def test_an_unusable_answer_is_not_a_transcript(
    mocker: MockerFixture, interaction: SimpleNamespace
) -> None:
    _serve(mocker, lambda _: interaction)

    assert await _fetcher().fetch_many(_IDS[:1]) == [None]


async def test_a_safety_block_is_not_a_transcript(mocker: MockerFixture) -> None:
    class _Blocked:
        status = "completed"
        usage = None
        output_text = PropertyMock(side_effect=ValueError("blocked"))

    _serve(mocker, lambda _: _Blocked())

    assert await _fetcher().fetch_many(_IDS[:1]) == [None]


async def test_records_tool_and_thought_tokens_as_billed(mocker: MockerFixture) -> None:
    _serve(mocker, lambda _: _interaction())
    update_span = mocker.patch(f"{_MODULE}.update_current_span")

    await _fetcher().fetch_many(_IDS[:1])

    assert update_span.call_args.kwargs["model"] == "gemini-model"
    assert update_span.call_args.kwargs["usage"] == {
        "prompt_tokens": 21,
        "completion_tokens": 4300,
        "total_tokens": 4321,
    }


async def test_concurrency_bounds_the_calls_in_flight(mocker: MockerFixture) -> None:
    in_flight = 0
    peak = 0

    async def _create(**_: Any) -> SimpleNamespace:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        in_flight -= 1
        return _interaction()

    client = SimpleNamespace(
        aio=SimpleNamespace(interactions=SimpleNamespace(create=_create))
    )
    mocker.patch(f"{_MODULE}.genai.Client", return_value=client)

    results = await _fetcher(concurrency=2).fetch_many(_IDS * 2)

    assert peak == 2
    assert None not in results
