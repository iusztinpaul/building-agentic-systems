from __future__ import annotations

from typing import Any

import pytest

from tree.memory.graph.judge import judge_contradiction
from tree.models.base import BaseLLM


class _StubLLM(BaseLLM):
    """Returns or raises a canned reply and records the prompts."""

    def __init__(self, reply: Any) -> None:
        self._reply = reply
        self.prompts: list[str] = []

    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        self.prompts.append(prompt)
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ({"is_contradiction": True, "confidence": 0.92}, (True, 0.92)),
        ({"is_contradiction": False, "confidence": 0.10}, (False, 0.10)),
        ('{"is_contradiction": true, "confidence": 0.5}', (True, 0.5)),
        ({"is_contradiction": "false", "confidence": 0.9}, (False, 0.9)),
        ({"is_contradiction": "True", "confidence": 0.9}, (True, 0.9)),
        ({"is_contradiction": True, "confidence": 1.5}, (True, 1.0)),
        ({"is_contradiction": True, "confidence": -0.5}, (True, 0.0)),
        ({"is_contradiction": True, "confidence": "high"}, (True, 0.0)),
    ],
)
async def test_verdict_is_parsed_and_confidence_clamped(
    reply: Any, expected: tuple[bool, float]
) -> None:
    llm = _StubLLM(reply)

    verdict = await judge_contradiction(
        llm=llm,
        new_statement="prefers light mode",
        old_statement="prefers dark mode",
    )

    assert verdict == expected
    assert "prefers light mode" in llm.prompts[0]
    assert "prefers dark mode" in llm.prompts[0]


@pytest.mark.parametrize(
    "reply", ["clearly not a dict", ["a list"], {}, RuntimeError("outage")]
)
async def test_unusable_reply_never_reports_a_contradiction(reply: Any) -> None:
    """A false positive would write a permanent ``superseded_by`` edge."""

    verdict = await judge_contradiction(
        llm=_StubLLM(reply), new_statement="a", old_statement="b"
    )

    assert verdict == (False, 0.0)
