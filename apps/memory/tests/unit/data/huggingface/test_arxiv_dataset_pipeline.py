"""``ingest_arxiv_dataset``: one dispatched window, chunk by chunk."""

import asyncio
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.config.app_config import DataConfig, app_config
from tree.config.sources import HuggingFaceDatasetSource
from tree.data.huggingface import arxiv_dataset_pipeline as pipeline
from tree.data.huggingface.arxiv_dataset_pipeline import (
    ARXIV_DATASET_ID,
    ingest_arxiv_dataset,
)
from tree.entities.documents import Document

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture(autouse=True)
def rows(mocker: MockerFixture) -> list[dict[str, Any]]:
    """Twenty dataset rows, sliced by the requested window; edit them in a test."""

    dataset = [{"id": f"2103.{i:05d}"} for i in range(20)]

    def _fetch(
        max_samples: int, batch_size: int, offset: int | None = None
    ) -> Iterator[list[dict[str, Any]]]:
        window = dataset[offset or 0 :][:max_samples]
        for start in range(0, len(window), batch_size):
            yield window[start : start + batch_size]

    mocker.patch.object(pipeline, "_fetch_dataset_batches", _fetch)
    mocker.patch.object(pipeline, "init_mongodb", new_callable=AsyncMock)
    return dataset


@pytest.fixture(autouse=True)
def load_document(mocker: MockerFixture) -> AsyncMock:
    return mocker.patch.object(
        pipeline,
        "_load_document",
        new_callable=AsyncMock,
        side_effect=lambda document: document,
    )


def _entry(**overrides: Any) -> HuggingFaceDatasetSource:
    return HuggingFaceDatasetSource(uri=ARXIV_DATASET_ID, **overrides)


def _ids(documents: list[Document]) -> list[str]:
    return [d.source_uri.removeprefix("https://arxiv.org/abs/") for d in documents]


async def test_ingests_the_dispatched_window_one_load_per_chunk(
    mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, "data", DataConfig(batch_size=3))
    load_batch = mocker.patch.object(
        pipeline,
        "load_batch",
        new_callable=AsyncMock,
        side_effect=pipeline.load_batch.fn,
    )

    result = await ingest_arxiv_dataset.fn(
        entry=_entry(max_samples=7, offset=5), user_id=_USER_ID
    )

    assert _ids(result) == [f"2103.{i:05d}" for i in range(5, 12)]
    assert {document.user_id for document in result} == {_USER_ID}
    assert [len(call.args[0]) for call in load_batch.await_args_list] == [3, 3, 1]


async def test_a_bad_row_never_sinks_its_batch(
    rows: list[dict[str, Any]], load_document: AsyncMock
) -> None:
    """Row 1 has no id, row 2 is a duplicate and row 3 fails to persist."""

    del rows[1]["id"]

    async def _load(document: Document) -> Document | None:
        if document.source_uri.endswith("00002"):
            return None
        if document.source_uri.endswith("00003"):
            raise RuntimeError("bad row")
        return document

    load_document.side_effect = _load

    result = await ingest_arxiv_dataset.fn(
        entry=_entry(max_samples=5), user_id=_USER_ID
    )

    assert _ids(result) == ["2103.00000", "2103.00004"]


async def test_enrichment_is_capped_and_optional_per_paper(
    mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_config, "data", DataConfig(concurrency=2))
    in_flight = 0
    peak = 0

    async def _fetch(source_uri: str) -> str:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        in_flight -= 1
        if source_uri.endswith("00001"):
            raise RuntimeError("boom")
        return "Full text"

    mocker.patch.object(pipeline, "_fetch_paper_content", _fetch)

    result = await ingest_arxiv_dataset.fn(
        entry=_entry(max_samples=6, fetch_content=True), user_id=_USER_ID
    )

    assert [document.content for document in result] == [
        "Full text",
        "",
        *["Full text"] * 4,
    ]
    assert peak == 2


async def test_papers_are_not_fetched_unless_the_source_asks(
    mocker: MockerFixture,
) -> None:
    fetch = mocker.patch.object(pipeline, "_fetch_paper_content")

    result = await ingest_arxiv_dataset.fn(
        entry=_entry(max_samples=2), user_id=_USER_ID
    )

    assert len(result) == 2
    fetch.assert_not_called()
