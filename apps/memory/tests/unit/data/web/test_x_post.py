"""X posts: which URLs are posts, and how one scraper record becomes a ``Document``."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.data.web import web, x_post
from tree.data.web.web_unlocker import BrightDataRequestError
from tree.entities.documents import SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_URL = "https://x.com/ada/status/1234567890"
_RECORD: dict[str, Any] = {
    "id": "1234567890",
    "user_posted": "ada",
    "name": "Ada Lovelace",
    "description": "  Make the harness disposable.\n\nKeep the context layer.  ",
    "date_posted": "2026-07-18T12:30:00.000Z",
}


@pytest.fixture
def collections(mocker: MockerFixture) -> list[tuple[str, list[dict[str, Any]]]]:
    """Every collection that was started, each answered with ``_RECORD``."""

    started: list[tuple[str, list[dict[str, Any]]]] = []

    async def _collect(
        dataset_id: str, inputs: list[dict[str, Any]], **_timing: float
    ) -> list[dict[str, Any]]:
        started.append((dataset_id, inputs))
        return [_RECORD]

    mocker.patch.object(x_post, "collect", _collect)
    return started


@pytest.mark.parametrize(
    ("url", "is_post"),
    [
        (_URL, True),
        ("https://twitter.com/ada/status/1234567890?s=20", True),
        ("https://mobile.x.com/ada/status/1234567890/photo/1", True),
        ("https://x.com/ada", False),
        ("https://x.com/i/lists/42", False),
        ("https://example.com/ada/status/1234567890", False),
        ("https://notx.com/ada/status/1234567890", False),
    ],
)
def test_only_a_status_url_on_x_is_a_post(url: str, is_post: bool) -> None:
    assert x_post.is_x_post(url) is is_post


async def test_a_post_is_collected_by_its_scraper_and_never_through_the_unlocker(
    collections: list[tuple[str, list[dict[str, Any]]]], mocker: MockerFixture
) -> None:
    unlocker = mocker.patch.object(web, "fetch_url")

    doc = await web.fetch_and_extract_web(_URL, _USER_ID)

    unlocker.assert_not_called()
    assert collections == [("gd_lwxkxvnf1cynvib9co", [{"url": _URL}])]
    assert doc.source_type == SourceType.WEB
    assert doc.source_uri == _URL
    assert doc.user_id == _USER_ID
    assert doc.title == "Make the harness disposable."
    assert doc.content == "Make the harness disposable.\n\nKeep the context layer."
    assert doc.summary == "Make the harness disposable. Keep the context layer."
    assert doc.authors == ["Ada Lovelace"]
    assert doc.date == datetime(2026, 7, 18, 12, 30, tzinfo=UTC)
    assert doc.metadata == {
        "extraction": "brightdata_x_posts",
        "post_id": "1234567890",
        "author_handle": "ada",
    }


@pytest.mark.parametrize(
    "record",
    [
        {"input": {"url": _URL}, "error": "Post not found", "error_code": "dead_page"},
        {**_RECORD, "description": "   "},
    ],
    ids=["failed-input", "blank-text"],
)
def test_a_record_without_post_text_is_refused(record: dict[str, Any]) -> None:
    with pytest.raises(BrightDataRequestError, match="no post text"):
        x_post.build_document(record, _URL, _USER_ID)


async def test_an_empty_collection_is_refused(mocker: MockerFixture) -> None:
    async def _collect(*_args: Any, **_timing: float) -> list[dict[str, Any]]:
        return []

    mocker.patch.object(x_post, "collect", _collect)

    with pytest.raises(BrightDataRequestError, match="no record"):
        await x_post.fetch_x_post(_URL, _USER_ID)


def test_a_record_without_a_date_or_a_name_still_builds() -> None:
    record = {"description": "Hello", "user_posted": "ada", "date_posted": None}

    doc = x_post.build_document(record, _URL, _USER_ID)

    assert doc.authors == ["ada"]
    assert doc.date is not None
    assert datetime.now(tz=UTC) - doc.date < timedelta(minutes=1)
