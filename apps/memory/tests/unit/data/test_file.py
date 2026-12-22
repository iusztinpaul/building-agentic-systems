from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from beanie import PydanticObjectId
from pytest_mock import MockerFixture

from tree.data.file.file import load_file_document, read_file
from tree.entities.documents import Document, SourceType

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")


class TestReadFile:
    @pytest.mark.parametrize(
        ("name", "raw", "expected"),
        [
            ("notes.txt", "hello world", "hello world"),
            ("readme.md", "# Title\nBody text", "# Title\nBody text"),
            ("page.html", "<html><body><p>Hello</p></body></html>", "Hello"),
        ],
        ids=["txt", "md", "html-to-plain-text"],
    )
    def test_reads_a_supported_file(
        self, tmp_path: Path, name: str, raw: str, expected: str
    ) -> None:
        path = tmp_path / name
        path.write_text(raw, encoding="utf-8")

        assert read_file(str(path)).strip() == expected

    def test_a_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            read_file(str(tmp_path / "nonexistent.txt"))

    def test_a_directory_raises(self, tmp_path: Path) -> None:
        with pytest.raises(IsADirectoryError):
            read_file(str(tmp_path))

    def test_an_unsupported_extension_raises(self, tmp_path: Path) -> None:
        pdf = tmp_path / "data.pdf"
        pdf.write_text("content", encoding="utf-8")

        with pytest.raises(ValueError, match="Unsupported file type"):
            read_file(str(pdf))

    def test_binary_content_raises_instead_of_being_ingested_garbled(
        self, tmp_path: Path
    ) -> None:
        binary = tmp_path / "broken.txt"
        binary.write_bytes(b"\x80\x81\x82\xff")

        with pytest.raises(UnicodeDecodeError):
            read_file(str(binary))


class TestLoadFileDocument:
    @pytest.fixture
    def documents(self, mocker: MockerFixture) -> SimpleNamespace:
        """The ``documents`` collection: empty, accepting every insert."""

        target = "tree.data.file.file.Document"
        return SimpleNamespace(
            find_one=mocker.patch(
                f"{target}.find_one", new_callable=AsyncMock, return_value=None
            ),
            insert=mocker.patch(f"{target}.insert", new_callable=AsyncMock),
        )

    @pytest.mark.parametrize(
        ("title", "stored_title"),
        [(None, "notes.txt"), ("My Title", "My Title")],
        ids=["default-title", "custom-title"],
    )
    async def test_stores_the_caller_s_content_without_opening_the_path(
        self, documents: SimpleNamespace, title: str | None, stored_title: str
    ) -> None:
        doc = await load_file_document(
            "/not/on/this/host/notes.txt", "Some content", _USER_ID, title=title
        )

        assert doc is not None
        documents.insert.assert_awaited_once()
        assert doc.user_id == _USER_ID
        assert doc.source_uri == "file:///not/on/this/host/notes.txt"
        assert doc.title == stored_title
        assert doc.content == "Some content"

    async def test_a_duplicate_of_the_same_user_is_skipped(
        self, documents: SimpleNamespace
    ) -> None:
        documents.find_one.return_value = Document(
            source_type=SourceType.FILE,
            source_uri="file:///home/u/dup.txt",
            user_id=_USER_ID,
        )

        assert await load_file_document("/home/u/dup.txt", "text", _USER_ID) is None

        documents.find_one.assert_awaited_once_with(
            {"user_id": _USER_ID, "source_uri": "file:///home/u/dup.txt"}
        )
        documents.insert.assert_not_awaited()

    @pytest.mark.parametrize("content", ["", "   \n\t"], ids=["empty", "whitespace"])
    async def test_blank_content_raises(self, content: str) -> None:
        with pytest.raises(ValueError, match="must not be empty"):
            await load_file_document("/home/u/empty.txt", content, _USER_ID)
