from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from pytest_mock import MockerFixture

from tree.data.huggingface.arxiv_dataset import (
    extract_document,
    fetch_dataset_batches,
    fetch_paper_content,
    parse_authors,
    parse_update_date,
)
from tree.entities.documents import SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_LOAD_DATASET = "tree.data.huggingface.arxiv_dataset.load_dataset"


class TestParseUpdateDate:
    @given(day=st.dates(min_value=date(1900, 1, 1)))
    def test_an_iso_day_becomes_its_utc_midnight(self, day: date) -> None:
        parsed = parse_update_date(f" {day.isoformat()} ")

        assert parsed == datetime(day.year, day.month, day.day, tzinfo=UTC)

    @pytest.mark.parametrize("value", [None, "", "not-a-date"])
    def test_an_unusable_date_falls_back_to_now(self, value: str | None) -> None:
        assert datetime.now(tz=UTC) - parse_update_date(value) < timedelta(minutes=1)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Jane Doe", ["Jane Doe"]),
        ("  Jane Doe ,  John Smith, ", ["Jane Doe", "John Smith"]),
        (None, ["Unknown"]),
        (" , ", ["Unknown"]),
    ],
)
def test_parse_authors(raw: str | None, expected: list[str]) -> None:
    assert parse_authors(raw) == expected


class TestExtractDocument:
    def test_maps_a_dataset_row(self) -> None:
        doc = extract_document(
            {
                "id": "2103.12345",
                "authors": "Jane Doe, John Smith",
                "title": "  A Study on Neural Networks  ",
                "categories": "cs.LG cs.AI",
                "abstract": "  We present a novel approach.  ",
                "update_date": "2021-03-24",
            },
            _USER_ID,
        )

        assert doc is not None
        assert doc.source_type == SourceType.HUGGINGFACE
        assert doc.source_uri == "https://arxiv.org/abs/2103.12345"
        assert doc.user_id == _USER_ID
        assert doc.title == "A Study on Neural Networks"
        assert doc.summary == "We present a novel approach."
        assert doc.content == ""
        assert doc.authors == ["Jane Doe", "John Smith"]
        assert doc.date == datetime(2021, 3, 24, tzinfo=UTC)

    def test_a_row_without_an_id_is_dropped(self) -> None:
        assert extract_document({"title": "No id"}, _USER_ID) is None

    def test_null_columns_become_empty_text(self) -> None:
        doc = extract_document(
            {
                "id": "2103.00001",
                "authors": None,
                "title": None,
                "abstract": None,
                "update_date": None,
            },
            _USER_ID,
        )

        assert doc is not None
        assert (doc.title, doc.summary, doc.authors) == ("", "", ["Unknown"])


class TestFetchPaperContent:
    @pytest.mark.parametrize(
        ("status", "body", "expected"),
        [
            (200, "<nav>Menu</nav><article>Full paper.</article>", "Full paper."),
            (200, "<nav>Menu</nav><main>Full paper.</main>", "Full paper."),
            (200, "<p>No article element</p>", ""),
            (404, "<article>Not found</article>", ""),
            (None, "", ""),
        ],
        ids=["article", "main", "no-article", "not-found", "connection-error"],
    )
    async def test_returns_the_paper_text_or_empty(
        self, mocker: MockerFixture, status: int | None, body: str, expected: str
    ) -> None:
        def _arxiv(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://arxiv.org/html/2401.00001"
            if status is None:
                raise httpx.ConnectError("connection failed")
            return httpx.Response(status, text=f"<html><body>{body}</body></html>")

        mocker.patch(
            "tree.data.huggingface.arxiv_dataset.httpx.AsyncClient",
            partial(httpx.AsyncClient, transport=httpx.MockTransport(_arxiv)),
        )

        assert await fetch_paper_content("https://arxiv.org/abs/2401.00001") == expected


class _FakeStreamingDataset:
    """The two operations of a streaming ``IterableDataset`` the ingest uses."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def skip(self, n: int) -> "_FakeStreamingDataset":
        return _FakeStreamingDataset(self._rows[n:])

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self._rows)


class TestFetchDatasetBatches:
    @given(
        row_count=st.integers(0, 30),
        max_samples=st.integers(0, 30),
        batch_size=st.integers(1, 10),
        offset=st.none() | st.integers(0, 30),
    )
    def test_batches_cover_exactly_the_requested_window(
        self, row_count: int, max_samples: int, batch_size: int, offset: int | None
    ) -> None:
        rows = [{"id": str(i)} for i in range(row_count)]

        with patch(_LOAD_DATASET, return_value=_FakeStreamingDataset(rows)):
            batches = list(fetch_dataset_batches(max_samples, batch_size, offset))

        start = offset or 0
        assert [row for batch in batches for row in batch] == rows[
            start : start + max_samples
        ]
        assert all(len(batch) == batch_size for batch in batches[:-1])
        assert all(1 <= len(batch) <= batch_size for batch in batches)

    def test_the_stream_starts_at_its_first_row_by_default(self) -> None:
        rows = [{"id": "1"}, {"id": "2"}]

        with patch(_LOAD_DATASET, return_value=_FakeStreamingDataset(rows)):
            assert list(fetch_dataset_batches(max_samples=2, batch_size=2)) == [rows]

    def test_a_negative_offset_raises(self) -> None:
        with (
            patch(_LOAD_DATASET, return_value=_FakeStreamingDataset([{"id": "1"}])),
            pytest.raises(ValueError, match="offset"),
        ):
            list(fetch_dataset_batches(max_samples=10, batch_size=5, offset=-1))
