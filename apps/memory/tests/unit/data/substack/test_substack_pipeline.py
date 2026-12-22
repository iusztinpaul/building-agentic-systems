"""``ingest_substack_article``: the online single-article path."""

from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.data.substack.substack_pipeline import ingest_substack_article
from tree.entities.documents import Document, SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_URL = "https://example.substack.com/p/article"


@pytest.fixture
def insert(mocker: MockerFixture) -> AsyncMock:
    """A live article page, over an empty ``documents`` collection."""

    mocker.patch(
        "tree.data.substack.substack.fetch_article",
        new_callable=AsyncMock,
        return_value=(
            "<title>Article</title><div class='body'>Read "
            "<a href='https://example.com/ref'>this</a></div>"
        ),
    )
    mocker.patch.object(Document, "find_one", new_callable=AsyncMock, return_value=None)
    return mocker.patch.object(Document, "insert", new_callable=AsyncMock)


async def test_persists_the_scraped_article_and_its_references(
    insert: AsyncMock,
) -> None:
    doc = await ingest_substack_article.fn(_URL, _USER_ID)

    assert doc is not None
    assert (doc.source_uri, doc.user_id) == (_URL, _USER_ID)
    assert (doc.title, doc.content) == ("Article", "Read this")
    [reference] = doc.references
    assert reference.source_type == SourceType.LATENT
    assert reference.source_uri == "https://example.com/ref"
    assert insert.await_count == 2


async def test_an_already_ingested_article_is_skipped(
    mocker: MockerFixture, insert: AsyncMock
) -> None:
    mocker.patch.object(
        Document,
        "find_one",
        new_callable=AsyncMock,
        return_value=Document(
            source_type=SourceType.SUBSTACK, source_uri=_URL, user_id=_USER_ID
        ),
    )

    assert await ingest_substack_article.fn(_URL, _USER_ID) is None

    insert.assert_not_awaited()
