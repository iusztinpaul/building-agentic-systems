"""``online_ingest`` routing and ``source_uri_for``."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.config.sources import (
    HuggingFaceDatasetSource,
    SubstackArticleSource,
    SubstackRssSource,
    WebSource,
)
from tree.data.online_pipeline import (
    ConversationSource,
    FileSource,
    OnlineSource,
    UrlSource,
    _get_configured_substack_domains,
    online_ingest,
    source_uri_for,
)

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def leaves(mocker: MockerFixture) -> Iterator[AsyncMock]:
    """Every leaf pipeline, faked; each returns its own name as the document.

    The configured sources name two custom Substack domains, next to a web page
    and a dataset id that must not be taken for one.
    """

    leaf = AsyncMock()
    for name, target in {
        "substack": "substack.substack_pipeline.ingest_substack_article",
        "youtube": "youtube.youtube_pipeline.ingest_youtube_video",
        "web": "web.web_pipeline.ingest_web_url",
        "file": "file.file_pipeline.ingest_file",
        "conversation": "conversation.conversation_pipeline.ingest_conversation",
    }.items():
        getattr(leaf, name).return_value = name
        mocker.patch(f"tree.data.{target}", getattr(leaf, name))
    mocker.patch(
        "tree.data.online_pipeline.default_configured_sources",
        return_value=[
            SubstackRssSource(uri="https://www.decodingai.com/feed"),
            SubstackArticleSource(uri="https://custom.blog/p/my-post"),
            WebSource(uri="https://web-only.blog/post"),
            HuggingFaceDatasetSource(uri="arxiv-community/arxiv_dataset"),
        ],
    )
    _get_configured_substack_domains.cache_clear()
    yield leaf
    _get_configured_substack_domains.cache_clear()


class TestOnlineIngest:
    @pytest.mark.parametrize(
        ("url", "leaf"),
        [
            ("https://newsletter.substack.com/p/article", "substack"),
            ("https://decodingai.com/p/my-article", "substack"),
            ("https://www.custom.blog/p/another", "substack"),
            ("https://www.youtube.com/watch?v=eYaWxljC4sA", "youtube"),
            ("https://m.youtube.com/watch?v=eYaWxljC4sA", "youtube"),
            ("https://youtu.be/eYaWxljC4sA", "youtube"),
            ("https://youtube.com:443/watch?v=eYaWxljC4sA", "youtube"),
            ("https://web-only.blog/other", "web"),
            ("https://notsubstack.com/p/article", "web"),
            ("https://youtube.com.example.org/watch?v=eYaWxljC4sA", "web"),
            ("https://github.com/anthropics/claude-code", "web"),
        ],
    )
    async def test_a_url_reaches_only_its_platform_s_pipeline(
        self, leaves: AsyncMock, url: str, leaf: str
    ) -> None:
        result = await online_ingest(UrlSource(uri=url), _USER_ID)

        assert result == leaf
        getattr(leaves, leaf).assert_awaited_once_with(url, _USER_ID)
        assert len(leaves.mock_calls) == 1

    @pytest.mark.parametrize(
        ("url", "reason"),
        [
            ("ftp://example.com/data.tar", "scheme"),
            ("file:///etc/passwd", "scheme"),
            ("example.com/no-scheme", "scheme"),
            ("https://", "missing a host"),
            ("https://www.youtube.com/feeds/videos.xml?channel_id=UC1", "youtube_rss"),
            ("https://m.youtube.com/feeds/videos.xml?channel_id=UC2", "youtube_rss"),
        ],
    )
    async def test_an_uningestable_url_raises_before_any_pipeline(
        self, leaves: AsyncMock, url: str, reason: str
    ) -> None:
        with pytest.raises(ValueError, match=reason):
            await online_ingest(UrlSource(uri=url), _USER_ID)

        assert leaves.mock_calls == []

    async def test_a_file_reaches_the_file_pipeline(self, leaves: AsyncMock) -> None:
        source = FileSource(path="/tmp/x.md", content="file text", title="T")

        assert await online_ingest(source, _USER_ID) == "file"

        leaves.file.assert_awaited_once_with("/tmp/x.md", "file text", _USER_ID, "T")

    async def test_a_conversation_reaches_the_conversation_pipeline(
        self, leaves: AsyncMock
    ) -> None:
        started_at = datetime(2026, 5, 17, tzinfo=UTC)
        source = ConversationSource(
            text="hi", title="T", session_uri="s://1", session_started_at=started_at
        )

        assert await online_ingest(source, _USER_ID) == "conversation"

        leaves.conversation.assert_awaited_once_with(
            "hi",
            _USER_ID,
            title="T",
            session_uri="s://1",
            session_started_at=started_at,
        )


class TestSourceUriFor:
    """The pre-flight duplicate lookup must key on the string each leaf stores."""

    @pytest.mark.parametrize(
        ("source", "source_uri"),
        [
            (
                UrlSource(uri="https://youtu.be/abc123XYZ_-?si=share"),
                "https://www.youtube.com/watch?v=abc123XYZ_-",
            ),
            (
                UrlSource(uri="https://m.youtube.com/watch?v=abc123XYZ_-"),
                "https://www.youtube.com/watch?v=abc123XYZ_-",
            ),
            (
                UrlSource(uri="https://www.youtube.com/@channel"),
                "https://www.youtube.com/@channel",
            ),
            (
                UrlSource(uri="https://example.com/post?utm_source=x#top"),
                "https://example.com/post",
            ),
            (
                UrlSource(uri="https://notyoutube.com/watch?v=abc123XYZ_-"),
                "https://notyoutube.com/watch?v=abc123XYZ_-",
            ),
            (FileSource(path="/tmp/a.md", content="body"), "file:///tmp/a.md"),
            (
                ConversationSource(text="hi", session_uri="claude-session://abc"),
                "claude-session://abc",
            ),
        ],
        ids=[
            "youtube-short",
            "youtube-mobile",
            "youtube-without-video-id",
            "web-tracked-link",
            "youtube-lookalike",
            "file",
            "conversation-session",
        ],
    )
    def test_is_the_stored_form(self, source: OnlineSource, source_uri: str) -> None:
        assert source_uri_for(source) == source_uri

    def test_a_conversation_without_a_session_uri_hashes_the_text(self) -> None:
        uri = source_uri_for(ConversationSource(text="hi"))

        assert re.fullmatch(r"conversation://[0-9a-f]{16}", uri)
