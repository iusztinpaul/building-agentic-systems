"""``tree.data.batch``: per-element isolation, the in-flight cap and the failure tally."""

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st
from prefect import flow, task

from tree.config.app_config import DataConfig, app_config
from tree.data.batch import (
    ItemFailureTally,
    gather_isolated,
    item_failures_message,
    parse_items_failed,
    track_item_failures,
)
from tree.flow_runs import PartialIngestError


async def _fail_on_two(x: int) -> int:
    if x == 2:
        raise RuntimeError("boom")
    return x


@task
async def _isolated_task(items: list[int]) -> list[int]:
    results, _ = await gather_isolated(items, _fail_on_two)
    return results


@flow
async def _isolated_flow(items: list[int]) -> list[int]:
    """A leaf batch flow with one feed-level gather in the body and one inside a task."""

    await gather_isolated(items, _fail_on_two)
    return await _isolated_task(items)


@flow
async def _flow_raising(message: str) -> None:
    raise PartialIngestError(message)


class _InFlightProbe:
    """A ``work`` that records the peak number of concurrent calls."""

    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0

    async def __call__(self, x: int) -> int:
        """Yield twice, so every task holding a slot starts before any finishes."""

        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.in_flight -= 1
        return x


class TestGatherIsolated:
    async def test_drops_failures_and_skips_but_counts_only_failures(self) -> None:
        async def _work(x: int) -> int | None:
            if x == 0:
                return None
            return await _fail_on_two(x)

        results, failures = await gather_isolated([4, 2, 0, 1, 2, 3], _work)

        assert results == [4, 1, 3]
        assert failures == 2

    async def test_the_peak_in_flight_count_equals_the_cap(self) -> None:
        probe = _InFlightProbe()

        results, _ = await gather_isolated(list(range(200)), probe, concurrency=50)

        assert probe.peak == 50
        assert results == list(range(200))

    async def test_the_default_cap_is_read_from_config_at_call_time(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(app_config, "data", DataConfig(concurrency=3))
        probe = _InFlightProbe()

        await gather_isolated(list(range(20)), probe)

        assert probe.peak == 3

    @pytest.mark.parametrize("concurrency", [0, -1])
    async def test_a_cap_below_one_raises_before_any_work(
        self, concurrency: int
    ) -> None:
        probe = _InFlightProbe()

        with pytest.raises(ValueError, match="concurrency"):
            await gather_isolated([1, 2], probe, concurrency=concurrency)

        assert probe.peak == 0


class TestItemFailureTally:
    async def test_counts_dropped_elements_and_keeps_the_first_error(self) -> None:
        with track_item_failures() as tally:
            await gather_isolated([1, 2, 3], _fail_on_two)
            await gather_isolated([2, 2], _fail_on_two)

        assert tally == ItemFailureTally(count=3, first_error="RuntimeError: boom")

    async def test_the_tally_closes_with_its_block(self) -> None:
        with track_item_failures() as tally:
            pass
        await gather_isolated([2], _fail_on_two)

        assert tally.count == 0

    async def test_counts_through_a_prefect_task_and_an_inline_subflow(self) -> None:
        with track_item_failures() as tally:
            await _isolated_flow([1, 2, 3])

        assert tally.count == 2

    async def test_an_error_without_a_message_names_the_type_and_the_item(
        self,
    ) -> None:
        async def _fail_silently(x: str) -> str:
            raise TimeoutError

        with track_item_failures() as tally:
            await gather_isolated(["source-" + "x" * 5000], _fail_silently)

        assert tally.first_error is not None
        assert tally.first_error.startswith("TimeoutError on 'source-xxx")
        assert len(tally.first_error) < 500


class TestItemFailuresMessage:
    """The worker formats it, the coordinator parses it, across a process hop."""

    @given(count=st.integers(min_value=1), first_error=st.text(max_size=80))
    def test_the_count_round_trips_whatever_the_first_error_says(
        self, count: int, first_error: str
    ) -> None:
        message = item_failures_message(
            ItemFailureTally(count=count, first_error=first_error)
        )

        assert parse_items_failed(f"PartialIngestError: {message}") == count

    async def test_the_count_survives_prefect_s_failed_state_wrapping(self) -> None:
        message = item_failures_message(ItemFailureTally(count=3, first_error="E: x"))

        state = await _flow_raising(message, return_state=True)

        assert state.is_failed()
        assert parse_items_failed(state.message) == 3

    @pytest.mark.parametrize(
        "message",
        [
            "flow run finished in state Crashed",
            "flow run finished in state Crashed (OOM while items_failed=3; x)",
            "PartialIngestError: items_failed=0; first: None",
        ],
        ids=["unrelated", "merely-mentions-the-token", "zero-count"],
    )
    def test_any_other_failure_carries_no_count(self, message: str) -> None:
        assert parse_items_failed(message) is None
