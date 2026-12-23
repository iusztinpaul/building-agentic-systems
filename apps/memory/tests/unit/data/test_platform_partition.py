"""``_partition_sources_by_platform``: the data coordinator's shard map."""

from hypothesis import given
from hypothesis import strategies as st

from tree.config.sources import (
    HuggingFaceDatasetSource,
    LocalFileSource,
    SourceEntry,
    SubstackArticleSource,
    SubstackRssSource,
    WebSource,
    YouTubeRssSource,
    YouTubeVideoSource,
)
from tree.data.huggingface.arxiv_dataset_pipeline import ARXIV_DATASET_ID
from tree.data.offline_pipeline import _partition_sources_by_platform

_PLATFORM_OF_TYPE = {
    "substack_rss": "substack",
    "substack_article": "substack",
    "youtube_rss": "youtube",
    "youtube_video": "youtube",
    "local_file": "local_file",
    "web": "custom",
}


@given(
    kinds=st.lists(
        st.sampled_from(
            [
                SubstackRssSource,
                SubstackArticleSource,
                YouTubeRssSource,
                YouTubeVideoSource,
                LocalFileSource,
                WebSource,
            ]
        ),
        max_size=12,
    )
)
def test_url_sources_land_in_one_ordered_shard_per_platform(
    kinds: list[type[SourceEntry]],
) -> None:
    sources = [
        kind(uri=f"https://example.com/{position}")
        for position, kind in enumerate(kinds)
    ]

    shards = _partition_sources_by_platform(sources)

    platforms = [{_PLATFORM_OF_TYPE[entry.type] for entry in s} for s in shards]
    assert all(len(platform) == 1 for platform in platforms)
    assert len({platform.pop() for platform in platforms}) == len(shards)

    positions = [[sources.index(entry) for entry in shard] for shard in shards]
    assert all(shard == sorted(shard) for shard in positions)
    assert sorted(p for shard in positions for p in shard) == list(range(len(sources)))


def test_each_huggingface_window_is_its_own_shard_after_the_url_platforms() -> None:
    web = WebSource(uri="https://d.example/page")
    article = SubstackArticleSource(uri="https://b.example/p/post")
    sources: list[SourceEntry] = [
        HuggingFaceDatasetSource(uri=ARXIV_DATASET_ID, max_samples=100, num_workers=2),
        web,
        HuggingFaceDatasetSource(uri=ARXIV_DATASET_ID, max_samples=0, num_workers=4),
        HuggingFaceDatasetSource(uri=ARXIV_DATASET_ID, max_samples=30, num_workers=3),
        article,
    ]

    shards = _partition_sources_by_platform(sources)

    assert shards[:2] == [[article], [web]]
    assert all(len(shard) == 1 for shard in shards[2:])
    assert [(s[0].offset, s[0].max_samples) for s in shards[2:]] == [
        (0, 50),
        (50, 50),
        (0, 10),
        (10, 10),
        (20, 10),
    ]


def test_local_files_form_one_shard_before_web() -> None:
    web = WebSource(uri="https://d.example/page")
    note = LocalFileSource(uri="data/notes/a.md")
    absolute_note = LocalFileSource(uri="/abs/b.md")

    shards = _partition_sources_by_platform([web, note, absolute_note])

    assert shards == [[note, absolute_note], [web]]
