import pytest
from pydantic import ValidationError

from tree.config.sources import (
    SourcesConfig,
    SubstackArticleSource,
    WebSource,
    YouTubeRssSource,
    YouTubeVideoSource,
)


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("https://news.ycombinator.com/item?id=123", WebSource),
        ("https://maximelabonne.substack.com/p/an-article", SubstackArticleSource),
        ("https://substack.com/something", SubstackArticleSource),
        ("https://www.youtube.com/watch?v=eYaWxljC4sA", YouTubeVideoSource),
        ("https://m.youtube.com/watch?v=eYaWxljC4sA", YouTubeVideoSource),
        ("https://youtu.be/eYaWxljC4sA", YouTubeVideoSource),
        ("https://www.youtube.com/shorts/abc123XYZ45", YouTubeVideoSource),
        (
            "https://www.youtube.com/feeds/videos.xml?channel_id=UCkyHDwRWMEl",
            YouTubeRssSource,
        ),
    ],
)
def test_the_type_of_an_untyped_entry_is_inferred_from_its_url(
    uri: str, expected: type
) -> None:
    (entry,) = SourcesConfig.model_validate([{"uri": uri}]).sources

    assert isinstance(entry, expected)
    assert entry.uri == uri


@pytest.mark.parametrize(
    ("key", "value"), [("max_sample", 10_000), ("batch_size", 50), ("num_workers", 0)]
)
def test_a_huggingface_key_that_would_be_misread_is_refused(
    key: str, value: int
) -> None:
    """A misspelled or retired key must not fall back to the default silently."""

    entry = {"type": "huggingface_dataset", "uri": "org/dataset", key: value}

    with pytest.raises(ValidationError, match=key):
        SourcesConfig.model_validate([entry])
