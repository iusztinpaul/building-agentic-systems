"""``data_etl_coordinator``: source selection, dispatch and per-tenant accounting."""

import json
from typing import Any

import pytest
from beanie import PydanticObjectId
from prefect.client.schemas.objects import FlowRun, StateType
from pytest_mock import MockerFixture

from tests.prefect_doubles import completed_flow_run, flow_run_in_state
from tree.config.sources import (
    HuggingFaceDatasetSource,
    SourceEntry,
    SubstackRssSource,
    WebSource,
    YouTubeVideoSource,
)
from tree.data.huggingface.arxiv_dataset_pipeline import ARXIV_DATASET_ID
from tree.data.offline_pipeline import data_etl_coordinator

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_OTHER_USER_ID = PydanticObjectId("507f1f77bcf86cd799439012")


def _patch_sources(
    mocker: MockerFixture, *, default: list[SourceEntry], file: list[SourceEntry]
) -> None:
    """``default`` is the no-flags set; ``file`` is what every listed file holds."""

    mocker.patch(
        "tree.data.offline_pipeline.default_configured_sources", return_value=default
    )
    mocker.patch(
        "tree.data.offline_pipeline.load_sources",
        side_effect=lambda files: [entry for _ in files for entry in file],
    )


def _patch_active_users(mocker: MockerFixture, *user_ids: PydanticObjectId) -> None:
    mocker.patch("tree.data.offline_pipeline.init_mongodb")
    mocker.patch(
        "tree.data.offline_pipeline.select_active_user_ids",
        return_value=list(user_ids),
    )


def _capture_dispatches(
    mocker: MockerFixture, outcomes: dict[str, FlowRun] | None = None
) -> list[dict[str, Any]]:
    """Record every worker's parameters; a run completes unless its first URI is in ``outcomes``."""

    dispatched: list[dict[str, Any]] = []

    async def _run_deployment(name: str, parameters: dict[str, Any]) -> FlowRun:
        dispatched.append(json.loads(json.dumps(parameters)))
        uri = parameters["sources"][0]["uri"]
        return (outcomes or {}).get(uri) or completed_flow_run()

    mocker.patch(
        "tree.data.offline_pipeline.run_deployment", side_effect=_run_deployment
    )
    return dispatched


async def test_dispatches_one_worker_per_platform_and_huggingface_window(
    mocker: MockerFixture,
) -> None:
    _patch_sources(
        mocker,
        default=[
            SubstackRssSource(uri="https://a.example/feed"),
            YouTubeVideoSource(uri="https://youtu.be/abc"),
            WebSource(uri="https://c.example/page"),
            HuggingFaceDatasetSource(
                uri=ARXIV_DATASET_ID, max_samples=1000, num_workers=4
            ),
        ],
        file=[],
    )
    _patch_active_users(mocker, _USER_ID, _OTHER_USER_ID)
    dispatched = _capture_dispatches(mocker)

    stats = await data_etl_coordinator(_USER_ID)

    assert (stats.shards_total, stats.succeeded, stats.failed) == (7, 7, 0)
    assert {params["user_id"] for params in dispatched} == {str(_USER_ID)}
    assert [
        (s["type"], s.get("offset")) for params in dispatched for s in params["sources"]
    ] == [
        ("substack_rss", None),
        ("youtube_video", None),
        ("web", None),
        ("huggingface_dataset", 0),
        ("huggingface_dataset", 250),
        ("huggingface_dataset", 500),
        ("huggingface_dataset", 750),
    ]


@pytest.mark.parametrize(
    ("source_files", "sources", "expected"),
    [
        (None, None, [["https://default.example"]]),
        (["listen.yaml"], None, [["https://file.example"]]),
        (
            None,
            [{"uri": "https://inline.example", "type": "web"}],
            [["https://inline.example"]],
        ),
        (
            ["listen.yaml"],
            [{"uri": "https://inline.example", "type": "web"}],
            [["https://file.example", "https://inline.example"]],
        ),
        ([], [], []),
    ],
    ids=["default", "files", "inline", "files-then-inline", "explicitly-empty"],
)
async def test_ingests_only_the_selected_sources(
    mocker: MockerFixture,
    source_files: list[str] | None,
    sources: list[dict[str, Any]] | None,
    expected: list[list[str]],
) -> None:
    _patch_sources(
        mocker,
        default=[WebSource(uri="https://default.example")],
        file=[WebSource(uri="https://file.example")],
    )
    dispatched = _capture_dispatches(mocker)

    stats = await data_etl_coordinator(
        _USER_ID, source_files=source_files, sources=sources
    )

    assert [[s["uri"] for s in params["sources"]] for params in dispatched] == expected
    assert stats.shards_total == len(expected)


async def test_without_a_user_every_active_user_is_ingested_and_accounted(
    mocker: MockerFixture,
) -> None:
    _patch_sources(
        mocker,
        default=[
            SubstackRssSource(uri="https://ok.example/feed"),
            YouTubeVideoSource(uri="https://youtu.be/crashed"),
            WebSource(uri="https://partial.example/page"),
        ],
        file=[],
    )
    _patch_active_users(mocker, _USER_ID, _OTHER_USER_ID)
    dispatched = _capture_dispatches(
        mocker,
        {
            "https://youtu.be/crashed": flow_run_in_state(StateType.CRASHED, "OOM"),
            "https://partial.example/page": flow_run_in_state(
                StateType.FAILED,
                "Flow run encountered an exception: PartialIngestError: "
                "items_failed=2; first: ConnectError: dns",
            ),
        },
    )

    stats = await data_etl_coordinator(user_id=None)

    users = [str(_USER_ID), str(_OTHER_USER_ID)]
    assert [params["user_id"] for params in dispatched] == [
        user for user in users for _ in range(3)
    ]
    assert (stats.shards_total, stats.succeeded, stats.failed) == (6, 4, 2)
    assert stats.items_failed == 4
    assert set(stats.failures) == {f"{user}:1" for user in users}
    assert set(stats.item_failures) == {f"{user}:2" for user in users}
