"""Unit tests for the pre-warm helpers of :mod:`tree.models.get_model`."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from tree.models.exceptions import ModelError
from tree.models.get_model import modal_backed_models, prewarm_models


class _Model:
    """Warms once ``release`` is set, then raises ``error`` when it has one."""

    def __init__(
        self,
        warm_key: str,
        *,
        release: asyncio.Event | None = None,
        error: Exception | None = None,
    ) -> None:
        self.warm_key = warm_key
        self.entered = asyncio.Event()
        self.warms = 0
        self.cancelled = False
        self._release = release
        self._error = error

    async def ensure_warm(self) -> None:
        self.entered.set()
        try:
            if self._release is not None:
                await self._release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if self._error is not None:
            raise self._error
        self.warms += 1


def _running_tasks() -> set[asyncio.Task[Any]]:
    """Subtract a reading taken before the call: the event loop is shared."""

    return {task for task in asyncio.all_tasks() if not task.done()}


async def test_distinct_servers_warm_concurrently() -> None:
    release = asyncio.Event()
    models = [_Model("app-a", release=release), _Model("app-b", release=release)]

    prewarm = asyncio.create_task(prewarm_models(*models))
    await asyncio.wait_for(
        asyncio.gather(*(model.entered.wait() for model in models)), timeout=1
    )
    release.set()
    await asyncio.wait_for(prewarm, timeout=1)

    assert [model.warms for model in models] == [1, 1]


async def test_two_models_on_one_server_warm_it_once() -> None:
    models = [_Model("app-a"), _Model("app-a")]

    await prewarm_models(*models)

    assert sum(model.warms for model in models) == 1


async def test_a_model_without_a_gate_is_skipped() -> None:
    gated = _Model("app-a")

    await prewarm_models(object(), gated)

    assert gated.warms == 1


async def test_the_first_failure_cancels_and_reaps_the_sibling() -> None:
    """A dead server must not wait out the other one's whole deadline."""

    sibling = _Model("app-a", release=asyncio.Event())
    failure = ModelError("HTTP 403")
    dead = _Model("app-b", release=sibling.entered, error=failure)
    before = _running_tasks()

    with pytest.raises(ModelError) as exc_info:
        await asyncio.wait_for(prewarm_models(dead, sibling), timeout=1)

    assert exc_info.value is failure
    assert sibling.cancelled
    assert _running_tasks() - before == set()


async def test_a_model_that_cannot_be_scheduled_leaves_no_task_behind() -> None:
    blocked = _Model("app-a", release=asyncio.Event())
    not_async = SimpleNamespace(warm_key="app-b", ensure_warm=lambda: None)
    before = _running_tasks()

    with pytest.raises(TypeError):
        await prewarm_models(blocked, not_async)

    assert _running_tasks() - before == set()


class TestModalBackedModels:
    """``modal_seam`` replaces the providers and both factories."""

    _BLOCKS = ("llm", "resolution_embedding", "search_embedding")

    def test_builds_only_the_blocks_modal_serves(self, modal_seam: Any) -> None:
        modal_seam.providers(llm="gemini", resolution="voyage", search="modal")

        assert modal_backed_models(*self._BLOCKS) == ["SEARCH-EMBEDDING"]
        modal_seam.llm.assert_not_called()
        modal_seam.embedding.assert_called_once()

    def test_every_modal_block_is_built_in_the_order_asked(
        self, modal_seam: Any
    ) -> None:
        modal_seam.providers(llm="modal", resolution="modal", search="modal")

        assert modal_backed_models(*self._BLOCKS) == [
            "LLM",
            "RESOLUTION-EMBEDDING",
            "SEARCH-EMBEDDING",
        ]
