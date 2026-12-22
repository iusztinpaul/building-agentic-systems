from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

import tree.data.web.web_pipeline as web_pipeline
from tree.config.app_config import DataConfig, app_config
from tree.config.sources import WebSource
from tree.data.batch import track_item_failures
from tree.data.web.web_pipeline import ingest_web_batch, ingest_web_url
from tree.entities.documents import Document, SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def events(mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The scrapes and loads in the order they happen, two URLs per chunk.

    A URI containing ``bad-scrape`` or ``bad-load`` fails in that step; one
    containing ``dup`` is already stored.
    """

    log: list[str] = []

    async def _scrape(url: str, user_id: PydanticObjectId) -> Document:
        log.append(f"scrape {url}")
        if "bad-scrape" in url:
            raise RuntimeError("scrape failed")
        return Document(source_type=SourceType.WEB, source_uri=url, user_id=user_id)

    async def _load(doc: Document) -> Document | None:
        assert doc.user_id == _USER_ID
        log.append(f"load {doc.source_uri}")
        if "bad-load" in doc.source_uri:
            raise RuntimeError("load failed")
        return None if "dup" in doc.source_uri else doc

    monkeypatch.setattr(app_config, "data", DataConfig(batch_size=2))
    mocker.patch.object(web_pipeline, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(web_pipeline, "fetch_and_extract_web", _scrape)
    mocker.patch.object(web_pipeline, "load_web_document", _load)
    return log


async def test_a_single_url_is_scraped_then_loaded(events: list[str]) -> None:
    doc = await ingest_web_url.fn("https://a.example", _USER_ID)

    assert doc is not None
    assert doc.source_uri == "https://a.example"
    assert events == ["scrape https://a.example", "load https://a.example"]


async def test_each_chunk_is_persisted_before_the_next_is_scraped(
    events: list[str],
) -> None:
    result = await ingest_web_batch(
        [WebSource(uri=f"https://{name}.example") for name in "abc"], _USER_ID
    )

    assert events == [
        "scrape https://a.example",
        "scrape https://b.example",
        "load https://a.example",
        "load https://b.example",
        "scrape https://c.example",
        "load https://c.example",
    ]
    assert [doc.source_uri for doc in result] == [
        "https://a.example",
        "https://b.example",
        "https://c.example",
    ]


async def test_failures_and_duplicates_never_stop_the_batch(
    events: list[str],
) -> None:
    names = ["bad-scrape", "a", "bad-load", "dup", "b"]

    with track_item_failures() as tally:
        result = await ingest_web_batch(
            [WebSource(uri=f"https://{name}.example") for name in names], _USER_ID
        )

    assert [doc.source_uri for doc in result] == [
        "https://a.example",
        "https://b.example",
    ]
    assert tally.count == 2
