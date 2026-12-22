"""``data_etl_worker``: per-platform dispatch of one shard and its failure report."""

import dataclasses
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.config.sources import (
    HuggingFaceDatasetSource,
    SourceEntry,
    SubstackArticleSource,
    SubstackRssSource,
    WebSource,
    YouTubeRssSource,
    YouTubeVideoSource,
)
from tree.data.batch import gather_isolated
from tree.data.huggingface.arxiv_dataset_pipeline import ARXIV_DATASET_ID
from tree.data.offline_pipeline import _PLATFORM_PIPELINES, data_etl_worker
from tree.entities.documents import Document
from tree.flow_runs import PartialIngestError

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture(autouse=True)
def init_mongodb(mocker: MockerFixture) -> AsyncMock:
    return mocker.patch(
        "tree.data.offline_pipeline.init_mongodb", new_callable=AsyncMock
    )


@pytest.fixture
def platforms(mocker: MockerFixture) -> AsyncMock:
    """Every platform flow, faked; each returns a one-string list naming itself."""

    flows = AsyncMock()
    for name in ("Substack", "YouTube", "Web", "arxiv"):
        getattr(flows, name).return_value = [name]
    mocker.patch(
        "tree.data.offline_pipeline._PLATFORM_PIPELINES",
        [
            dataclasses.replace(p, batch_fn=getattr(flows, p.label))
            for p in _PLATFORM_PIPELINES
        ],
    )
    mocker.patch.dict(
        "tree.data.offline_pipeline._HUGGINGFACE_DATASET_HANDLERS",
        {ARXIV_DATASET_ID: flows.arxiv},
    )
    return flows


@pytest.mark.parametrize("serialized", [False, True], ids=["typed", "serialized"])
async def test_each_platform_gets_its_typed_entries_in_one_call(
    platforms: AsyncMock, init_mongodb: AsyncMock, serialized: bool
) -> None:
    """The coordinator sends a shard serialized; both shapes ingest alike, Web last."""

    web = WebSource(uri="https://martinfowler.com/articles/microservices.html")
    channel = YouTubeRssSource(
        uri="https://www.youtube.com/feeds/videos.xml?channel_id=UC1"
    )
    video = YouTubeVideoSource(uri="https://youtu.be/eYaWxljC4sA")
    feed = SubstackRssSource(uri="https://example.com/feed")
    article = SubstackArticleSource(uri="https://example.com/p/article")
    arxiv = HuggingFaceDatasetSource(
        uri=ARXIV_DATASET_ID, max_samples=250, offset=250, fetch_content=True
    )
    shard: list[SourceEntry] = [arxiv, web, channel, feed, video, article]

    result = await data_etl_worker(
        _USER_ID, [entry.model_dump() for entry in shard] if serialized else shard
    )

    init_mongodb.assert_awaited_once()
    assert result == ["Substack", "YouTube", "Web", "arxiv"]
    platforms.Substack.assert_awaited_once_with([feed, article], _USER_ID)
    platforms.YouTube.assert_awaited_once_with([channel, video], _USER_ID)
    platforms.Web.assert_awaited_once_with([web], _USER_ID)
    platforms.arxiv.assert_awaited_once_with(arxiv, _USER_ID)


async def test_a_platform_absent_from_the_shard_is_not_run(
    platforms: AsyncMock,
) -> None:
    result = await data_etl_worker(
        _USER_ID, [YouTubeVideoSource(uri="https://youtu.be/abc")]
    )

    assert result == ["YouTube"]
    platforms.Substack.assert_not_awaited()
    platforms.Web.assert_not_awaited()
    platforms.arxiv.assert_not_awaited()


async def test_an_unknown_huggingface_dataset_raises(platforms: AsyncMock) -> None:
    with pytest.raises(ValueError, match="someone/unregistered-dataset"):
        await data_etl_worker(
            _USER_ID, [HuggingFaceDatasetSource(uri="someone/unregistered-dataset")]
        )


async def test_failed_items_fail_the_run_after_the_whole_shard_ran(
    platforms: AsyncMock,
) -> None:
    async def _drop_unreachable(entry: SourceEntry) -> str:
        if "unreachable" in entry.uri:
            raise ConnectionError(f"cannot reach {entry.uri}")
        return entry.uri

    async def _substack_dropping_one_feed(
        entries: list[SourceEntry], user_id: PydanticObjectId
    ) -> list[Document]:
        await gather_isolated(entries, _drop_unreachable)
        return []

    platforms.Substack.side_effect = _substack_dropping_one_feed

    with pytest.raises(PartialIngestError) as error:
        await data_etl_worker(
            _USER_ID,
            [
                SubstackRssSource(uri="https://unreachable.example/feed"),
                SubstackRssSource(uri="https://ok.example/feed"),
                WebSource(uri="https://ok.example/post"),
            ],
        )

    platforms.Web.assert_awaited_once()
    assert str(error.value) == (
        "items_failed=1; first: ConnectionError: cannot reach "
        "https://unreachable.example/feed"
    )
