import datetime
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from prefect.client.schemas.objects import State, StateType

from tree.cli import (
    build_online_source,
    wait_for_dispatch,
    wait_for_flow_run,
    warn_ignored_config_overrides,
)
from tree.data.online_pipeline import FileSource, UrlSource
from tree.online import IngestReceipt


class TestBuildOnlineSource:
    @pytest.mark.parametrize(
        "url", ["https://example.com/post", "http://example.com/post"]
    )
    def test_http_url_builds_url_source(self, url: str) -> None:
        source = build_online_source(url, title=None)

        assert isinstance(source, UrlSource)
        assert source.uri == url

    def test_a_file_is_read_here_and_keyed_by_its_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        file = tmp_path / "local.md"
        file.write_text("# local")
        monkeypatch.chdir(tmp_path)

        source = build_online_source("local.md", title="My notes")

        assert source == FileSource(
            path=str(file.resolve()), content="# local", title="My notes"
        )


class TestWaitForDispatch:
    @pytest.mark.parametrize(
        "result",
        [
            {"status": "scheduled", "flow_run_id": "abc"},
            IngestReceipt(
                source_uri="file:///tmp/notes.md",
                duplicate=False,
                flow_run_id="abc",
                status="scheduled",
            ),
        ],
    )
    async def test_waits_on_the_submitted_flow_run(
        self, mocker, result: dict[str, str] | IngestReceipt
    ) -> None:
        mock_wait = mocker.patch("tree.cli.wait_for_flow_run", new_callable=AsyncMock)

        await wait_for_dispatch(result)

        mock_wait.assert_awaited_once_with("abc")

    async def test_wait_for_dispatch_skips_duplicate_receipt(
        self, mocker, caplog
    ) -> None:
        mock_wait = mocker.patch("tree.cli.wait_for_flow_run", new_callable=AsyncMock)
        receipt = IngestReceipt(
            source_uri="file:///tmp/notes.md",
            duplicate=True,
            document_id="507f1f77bcf86cd799439012",
            flow_run_id=None,
            status="duplicate",
        )

        with caplog.at_level(logging.INFO, logger="tree.cli"):
            await wait_for_dispatch(receipt)

        mock_wait.assert_not_awaited()
        assert "507f1f77bcf86cd799439012" in caplog.text


_FLOW_RUN_ID = "0c8e6f5e-6a0b-4f3e-9d6c-2f1f4b0f9a11"


def _patch_prefect_client(
    mocker, state: State, log_messages: list[str] | None = None
) -> None:
    """Fake ``get_client()``: ``log_messages`` once, a flow run already in ``state``."""

    logs = [
        SimpleNamespace(
            timestamp=datetime.datetime(2026, 10, 3, tzinfo=datetime.UTC),
            level=logging.ERROR,
            message=message,
        )
        for message in log_messages or []
    ]
    client = MagicMock()
    client.api_url = "http://localhost:4200/api"
    client.read_logs = AsyncMock(side_effect=[logs, []])
    client.read_flow_run = AsyncMock(return_value=SimpleNamespace(state=state))
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=client)
    context.__aexit__ = AsyncMock(return_value=None)
    mocker.patch("tree.cli.get_client", return_value=context)


class TestWaitForFlowRun:
    """The terminal verdict an operator reads after ``make memory-run-*``."""

    async def test_a_failed_run_exits_non_zero_with_its_failure_message(
        self, mocker, caplog
    ) -> None:
        message = (
            "Flow run encountered an exception: PartialIngestError: "
            "offline-pipeline finished with failures: extraction user=u1 1/1 "
            "shards failed (shard=0: AutoReconnect)"
        )
        _patch_prefect_client(
            mocker, State(type=StateType.FAILED, name="Failed", message=message)
        )

        with caplog.at_level(logging.INFO, logger="tree.cli"):
            with pytest.raises(SystemExit) as exit_info:
                await wait_for_flow_run(_FLOW_RUN_ID)

        assert exit_info.value.code == 1
        assert message in caplog.text
        assert "Flow completed successfully" not in caplog.text

    async def test_a_streamed_failure_is_printed_once(self, mocker, caplog) -> None:
        text = (
            "offline-pipeline finished with failures: extraction user=u1 1/1 "
            "shards failed (shard=0: AutoReconnect)"
        )
        message = f"Flow run encountered an exception: PartialIngestError: {text}"
        _patch_prefect_client(
            mocker,
            State(type=StateType.FAILED, name="Failed", message=message),
            log_messages=[
                f"Encountered exception during execution: PartialIngestError('{text}')",
                f"Finished in state Failed('{message}')",
            ],
        )

        with caplog.at_level(logging.INFO, logger="tree.cli"):
            with pytest.raises(SystemExit) as exit_info:
                await wait_for_flow_run(_FLOW_RUN_ID)

        assert exit_info.value.code == 1
        assert caplog.text.count(text) == 1
        assert "Finished in state" not in caplog.text
        assert "Flow finished with state: Failed — see the error above" in caplog.text

    async def test_a_completed_run_reports_success_without_exiting(
        self, mocker, caplog
    ) -> None:
        _patch_prefect_client(mocker, State(type=StateType.COMPLETED))

        with caplog.at_level(logging.INFO, logger="tree.cli"):
            await wait_for_flow_run(_FLOW_RUN_ID)

        assert "Done. Flow completed successfully." in caplog.text


class TestWarnIgnoredConfigOverrides:
    """Dispatch forwards no environment, so an override set here never applies."""

    @pytest.fixture(autouse=True)
    def _no_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in list(os.environ):
            if name.startswith(("TREE_MODELS__", "TREE_MODAL__")):
                monkeypatch.delenv(name)

    def test_one_warning_names_every_ignored_override(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        overrides = {"TREE_MODELS__LLM__PROVIDER", "TREE_MODAL__REQUEST_TIMEOUT_S"}
        for name in overrides:
            monkeypatch.setenv(name, "1")

        with caplog.at_level(logging.WARNING, logger="tree.cli"):
            warn_ignored_config_overrides("TREE_MODELS__", "TREE_MODAL__")

        (record,) = caplog.records
        assert all(name in record.getMessage() for name in overrides)

    def test_variables_that_are_not_these_overrides_stay_quiet(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TREE_MEMORY__MODE", "rag")
        monkeypatch.setenv("TREE_MODAL_DRY_RUN", "1")

        with caplog.at_level(logging.WARNING, logger="tree.cli"):
            warn_ignored_config_overrides("TREE_MODELS__", "TREE_MODAL__")

        assert caplog.records == []
