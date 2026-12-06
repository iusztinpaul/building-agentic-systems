"""Unit tests for the offline ``local_file`` source: ``ingest_local_file_batch``.

The offline worker reads ``local_file`` sources itself (unlike the online/MCP
``ingest_file`` path, where the caller reads), and keys each Document on the
RESOLVED absolute path. A missing file fails that one item, never the batch.
"""

from pathlib import Path

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.config.sources import LocalFileSource, load_sources
from tree.data.batch import track_item_failures
from tree.data.file import file_pipeline
from tree.data.file.file_pipeline import ingest_local_file_batch

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


@pytest.fixture
def mock_load(mocker: MockerFixture) -> object:
    mocker.patch.object(file_pipeline, "init_mongodb", mocker.AsyncMock())
    return mocker.patch.object(
        file_pipeline,
        "load_file_document",
        mocker.AsyncMock(side_effect=lambda path, content, user_id: f"doc:{path}"),
    )


class TestIngestLocalFileBatch:
    async def test_reads_file_and_keys_on_resolved_absolute_path(
        self, tmp_path: Path, mock_load: object
    ) -> None:
        note = tmp_path / "note.md"
        note.write_text("# Note\nbody", encoding="utf-8")

        docs = await ingest_local_file_batch.fn(
            [LocalFileSource(uri=str(note))], _USER_ID
        )

        assert docs == [f"doc:{note.resolve()}"]
        mock_load.assert_awaited_once_with(  # type: ignore[attr-defined]
            str(note.resolve()), "# Note\nbody", _USER_ID
        )

    async def test_relative_path_resolves_under_the_repo_root(
        self, mock_load: object
    ) -> None:
        docs = await ingest_local_file_batch.fn(
            [LocalFileSource(uri="sources/end_to_end.yaml")], _USER_ID
        )

        assert len(docs) == 1
        path_arg = mock_load.await_args.args[0]  # type: ignore[attr-defined]
        assert Path(path_arg).is_absolute()
        assert path_arg.endswith("sources/end_to_end.yaml")

    async def test_missing_file_fails_one_item_not_the_batch(
        self, tmp_path: Path, mock_load: object
    ) -> None:
        present = tmp_path / "present.md"
        present.write_text("text", encoding="utf-8")

        with track_item_failures() as tally:
            docs = await ingest_local_file_batch.fn(
                [
                    LocalFileSource(uri=str(tmp_path / "missing.md")),
                    LocalFileSource(uri=str(present)),
                ],
                _USER_ID,
            )

        assert docs == [f"doc:{present.resolve()}"]
        assert tally.count == 1
        assert "FileNotFoundError" in (tally.first_error or "")


class TestLocalFileSourceParsing:
    def test_typed_local_file_entry_parses(self, tmp_path: Path) -> None:
        source_file = tmp_path / "sources.yaml"
        source_file.write_text(
            "- uri: data/notes/a.md\n  type: local_file\n", encoding="utf-8"
        )

        (entry,) = load_sources([source_file])

        assert isinstance(entry, LocalFileSource)
        assert entry.uri == "data/notes/a.md"
