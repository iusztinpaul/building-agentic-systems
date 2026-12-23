"""``ingest_substack_batch``: feeds and single articles through one chunked load."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

import tree.data.substack.substack_pipeline_batch as sub
from tree.config.app_config import DataConfig, app_config
from tree.config.sources import SubstackArticleSource, SubstackRssSource
from tree.data.batch import track_item_failures
from tree.data.substack.substack import entry_content_html
from tree.entities.documents import Document, SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def events(mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The scrapes and loads in the order they happen, two items per chunk.

    A URI containing ``bad`` fails to fetch, one containing ``dup`` is already stored.
    """

    log: list[str] = []

    async def _fetch_feed(feed_url: str) -> list[dict[str, Any]]:
        if "bad" in feed_url:
            raise RuntimeError("feed fetch failed")
        return [
            {"link": f"{feed_url}/{i}", "content": [{"value": "embedded"}]}
            for i in range(3)
        ]

    async def _scrape(url: str, user_id: PydanticObjectId) -> tuple[Document, str]:
        log.append(f"scrape {url}")
        if "bad" in url:
            raise RuntimeError("scrape failed")
        doc = Document(source_type=SourceType.SUBSTACK, source_uri=url, user_id=user_id)
        return doc, "scraped"

    async def _load(doc: Document, raw_entry: dict[str, Any]) -> Document | None:
        assert doc.user_id == _USER_ID
        log.append(f"load {doc.source_uri} {entry_content_html(raw_entry)}")
        return None if "dup" in doc.source_uri else doc

    monkeypatch.setattr(app_config, "data", DataConfig(batch_size=2))
    mocker.patch.object(sub, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(sub, "fetch_rss_feed", _fetch_feed)
    mocker.patch.object(sub, "fetch_and_extract", _scrape)
    mocker.patch.object(sub, "load_document", _load)
    return log


async def test_each_chunk_scrapes_only_its_own_articles_then_loads(
    events: list[str],
) -> None:
    result = await sub.ingest_substack_batch.fn(
        [
            SubstackArticleSource(uri="https://a.example"),
            SubstackRssSource(uri="feed"),
            SubstackArticleSource(uri="https://b.example"),
        ],
        _USER_ID,
    )

    assert events == [
        "load feed/0 embedded",
        "load feed/1 embedded",
        "scrape https://a.example",
        "load feed/2 embedded",
        "load https://a.example scraped",
        "scrape https://b.example",
        "load https://b.example scraped",
    ]
    assert [doc.source_uri for doc in result] == [
        "feed/0",
        "feed/1",
        "feed/2",
        "https://a.example",
        "https://b.example",
    ]


async def test_max_items_keeps_the_first_items_of_its_own_feed(
    events: list[str],
) -> None:
    result = await sub.ingest_substack_batch.fn(
        [SubstackRssSource(uri="capped", max_items=1), SubstackRssSource(uri="whole")],
        _USER_ID,
    )

    assert [doc.source_uri for doc in result] == [
        "capped/0",
        "whole/0",
        "whole/1",
        "whole/2",
    ]


async def test_failures_and_duplicates_never_stop_the_shard(
    events: list[str],
) -> None:
    with track_item_failures() as tally:
        result = await sub.ingest_substack_batch.fn(
            [
                SubstackRssSource(uri="bad-feed"),
                SubstackArticleSource(uri="https://bad.example/1"),
                SubstackArticleSource(uri="https://dup.example"),
                SubstackArticleSource(uri="https://bad.example/2"),
                SubstackArticleSource(uri="https://ok.example"),
            ],
            _USER_ID,
        )

    assert [doc.source_uri for doc in result] == ["https://ok.example"]
    assert tally.count == 3
