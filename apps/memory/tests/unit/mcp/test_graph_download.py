"""The **Graph download**: the delivery helper every visualization tool returns
through, and the ``graphs://`` resource that serves the stored page back.

**Graph file** rows go to the real test database, so the owner scoping is
proven against Mongo.
"""

import base64
import gzip
import json
import re
import secrets
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ResourceError
from mcp.shared.exceptions import McpError
from mcp.types import BlobResourceContents
from pymongo.errors import PyMongoError, ServerSelectionTimeoutError

from tree.config.app_config import app_config
from tree.entities.graph_files import GraphFile
from tree.mcp import server as server_module
from tree.mcp.graph_download import DOWNLOAD_CONTRACT, _graph_tool_result, graph_file
from tree.mcp.request_user import RequestUserError
from tree.memory.graph.types import QueryResult
from tree.memory.visualize.graph import render_graph_html, to_graph_payload

_UID = "65f1a2b3c4d5e6f7a8b9c0d1"
_TOKEN_NAME = re.compile(r"[A-Za-z0-9_-]{22}\.html\.gz")
_UNKNOWN_NAME = "Q2hhbmdlTWVQbGVhc2UxMj.html.gz"


def _payload() -> dict:
    alice, paper = f"{_UID}:person:alice", f"{_UID}:document:paper"
    return to_graph_payload(
        QueryResult(
            nodes=[
                {"_id": alice, "kind": "node", "type": "person", "properties": {}},
                {"_id": paper, "kind": "node", "type": "document", "properties": {}},
            ],
            edges=[
                {
                    "_id": f"{alice}|mentions|{paper}",
                    "kind": "edge",
                    "type": "mentions",
                    "source_node_id": alice,
                    "target_node_id": paper,
                }
            ],
        )
    )


def _make_ctx(transport: str = "streamable-http") -> MagicMock:
    ctx = MagicMock()
    ctx.transport = transport
    return ctx


@pytest.fixture
def graphs_dir(mocker, tmp_path: Path) -> Path:
    """Where the local file is written — empty unless stdio wrote one."""

    mocker.patch("tree.memory.visualize.graph.GRAPHS_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def browser_open(mocker) -> MagicMock:
    return mocker.patch("tree.mcp.graph_download.webbrowser.open", return_value=False)


async def _stored(name: str) -> GraphFile:
    row = await GraphFile.find_one(GraphFile.name == name)
    assert row is not None, name
    return row


async def test_http_stores_the_page_for_the_request_user_and_answers_a_link(
    graphs_dir: Path, browser_open: MagicMock, request_user_id: PydanticObjectId
) -> None:
    payload = _payload()

    result = await _graph_tool_result(
        _make_ctx(), payload, "SUMMARY", user_id=request_user_id, query="alice"
    )

    text_block, link_block = result.content
    assert _TOKEN_NAME.fullmatch(link_block.name)
    row = await _stored(link_block.name)
    assert row.user_id == request_user_id
    assert gzip.decompress(row.html_gz).decode("utf-8") == render_graph_html(payload)
    assert str(link_block.uri) == f"graphs://{row.name}"
    assert text_block.text.startswith("SUMMARY. ")
    assert DOWNLOAD_CONTRACT in text_block.text
    assert json.dumps(payload["nodes"][0]) not in text_block.text
    assert list(graphs_dir.iterdir()) == []
    browser_open.assert_not_called()


async def test_every_render_gets_its_own_token(
    request_user_id: PydanticObjectId,
) -> None:
    names = {
        (
            await _graph_tool_result(
                _make_ctx(), _payload(), "S", user_id=request_user_id
            )
        )
        .content[1]
        .name
        for _ in range(2)
    }

    assert len(names) == 2


@pytest.mark.parametrize(
    ("ttl_seconds", "sentence"),
    [
        (300, "expires in about 5 minutes."),
        (90, "expires in about 1 minute."),
        (30, "expires in about 1 minute."),
    ],
)
async def test_the_expiry_sentence_follows_the_configured_ttl(
    mocker, request_user_id: PydanticObjectId, ttl_seconds: int, sentence: str
) -> None:
    mocker.patch.object(app_config.mcp, "graph_file_ttl_seconds", ttl_seconds)

    result = await _graph_tool_result(
        _make_ctx(), _payload(), "S", user_id=request_user_id
    )

    assert result.content[0].text.endswith(sentence)


async def test_stdio_also_saves_and_opens_the_local_file(
    graphs_dir: Path, browser_open: MagicMock, request_user_id: PydanticObjectId
) -> None:
    browser_open.return_value = True
    payload = _payload()

    result = await _graph_tool_result(
        _make_ctx("stdio"), payload, "SUMMARY", user_id=request_user_id, query="alice"
    )

    text_block, link_block = result.content
    assert (await _stored(link_block.name)).user_id == request_user_id
    (written,) = graphs_dir.iterdir()
    assert written.read_text(encoding="utf-8") == render_graph_html(payload)
    browser_open.assert_called_once_with(written.resolve().as_uri())
    assert str(written) in text_block.text
    assert DOWNLOAD_CONTRACT not in text_block.text


@pytest.mark.parametrize(
    "open_outcome",
    [{"return_value": False}, {"side_effect": RuntimeError("no browser")}],
    ids=["open-returns-false", "open-raises"],
)
async def test_a_failed_browser_open_answers_the_path_and_the_download_steps(
    graphs_dir: Path,
    browser_open: MagicMock,
    request_user_id: PydanticObjectId,
    open_outcome: dict,
) -> None:
    browser_open.configure_mock(**open_outcome)

    result = await _graph_tool_result(
        _make_ctx("stdio"), _payload(), "SUMMARY", user_id=request_user_id
    )

    text_block, link_block = result.content
    assert link_block.type == "resource_link"
    assert str(graphs_dir) in text_block.text
    assert DOWNLOAD_CONTRACT in text_block.text


@pytest.mark.parametrize("transport", ["streamable-http", "stdio"])
async def test_a_failed_insert_answers_storage_unavailable_and_delivers_nothing(
    mocker,
    graphs_dir: Path,
    browser_open: MagicMock,
    request_user_id: PydanticObjectId,
    transport: str,
) -> None:
    mocker.patch.object(
        GraphFile, "insert", side_effect=ServerSelectionTimeoutError("mongo down")
    )

    result = await _graph_tool_result(
        _make_ctx(transport), _payload(), "SUMMARY", user_id=request_user_id
    )

    answer = json.loads(result)
    assert (answer["error_type"], answer["retryable"]) == ("storage_unavailable", True)
    assert list(graphs_dir.iterdir()) == []
    browser_open.assert_not_called()


async def _insert_row(user_id: PydanticObjectId) -> tuple[GraphFile, str]:
    """Store a rendered graph the way the helper does; return it and its HTML."""

    html = render_graph_html(_payload())
    row = GraphFile(
        user_id=user_id,
        name=secrets.token_urlsafe(16) + ".html.gz",
        html_gz=gzip.compress(html.encode("utf-8")),
    )
    await row.insert()
    return row, html


async def test_another_users_row_reads_exactly_like_an_unknown_one() -> None:
    foreign_row, _ = await _insert_row(PydanticObjectId())
    messages = []

    for name in (foreign_row.name, _UNKNOWN_NAME):
        with pytest.raises(ResourceError) as raised:
            await graph_file(name, MagicMock())
        messages.append(str(raised.value).replace(name, "<name>"))

    assert messages[0] == messages[1]
    assert "not found or expired" in messages[0]


@pytest.mark.parametrize(
    "bad_name",
    [
        "../Q2hhbmdlTWVQbGVhc2UxMj.html.gz",
        "../../../etc/passwd.gz",
        "Q2hhbmdlTWVQbGVhc2UxMj.txt.gz",
        "Q2hhbmdlTWVQbGVhc2UxM.html.gz",
        "Q2hhbmdlTWVQbGVhc2UxMj.html.gz\n",
    ],
)
async def test_a_name_the_server_never_handed_out_is_rejected_before_any_lookup(
    bad_name: str, _patched_request_user: AsyncMock
) -> None:
    with pytest.raises(ResourceError, match="^Invalid graph file name"):
        await graph_file(bad_name, MagicMock())

    _patched_request_user.assert_not_awaited()


async def test_an_unresolved_user_reaches_the_reader_with_the_seams_message(
    _patched_request_user: AsyncMock,
) -> None:
    _patched_request_user.side_effect = RequestUserError("no such user")

    with pytest.raises(ResourceError, match="^no such user$"):
        await graph_file(_UNKNOWN_NAME, MagicMock())


@pytest.mark.parametrize("failing", ["seam", "find_one"])
async def test_an_unreachable_store_hides_the_driver_error(
    mocker, _patched_request_user: AsyncMock, failing: str
) -> None:
    error = PyMongoError("secret-host:27017 unreachable")
    if failing == "seam":
        _patched_request_user.side_effect = error
    else:
        mocker.patch.object(GraphFile, "find_one", side_effect=error)

    with pytest.raises(ResourceError) as raised:
        await graph_file(_UNKNOWN_NAME, MagicMock())

    assert "secret-host" not in str(raised.value)


async def _bare_server(*, mask_error_details: bool = False) -> FastMCP:
    """The registered resource template on a server without the app lifespan."""

    server = FastMCP("graph-download-test", mask_error_details=mask_error_details)
    server.add_template(
        await server_module.mcp.get_resource_template("graphs://{name}")
    )
    return server


async def test_a_client_reads_the_download_as_a_base64_gzip_blob(
    request_user_id: PydanticObjectId,
) -> None:
    row, html = await _insert_row(request_user_id)

    async with Client(await _bare_server()) as client:
        (content,) = await client.read_resource(f"graphs://{row.name}")

    assert isinstance(content, BlobResourceContents)
    assert content.mimeType == "application/gzip"
    assert gzip.decompress(base64.b64decode(content.blob)).decode("utf-8") == html


async def test_the_not_found_message_survives_error_masking() -> None:
    async with Client(await _bare_server(mask_error_details=True)) as client:
        with pytest.raises(McpError, match="not found or expired"):
            await client.read_resource(f"graphs://{_UNKNOWN_NAME}")


async def test_the_documented_shell_command_decodes_the_blob(
    tmp_path: Path, request_user_id: PydanticObjectId
) -> None:
    row, html = await _insert_row(request_user_id)
    (content,) = (await graph_file(row.name, MagicMock())).contents
    (tmp_path / "blob.b64").write_text(base64.b64encode(content.content).decode())
    match = re.search(r"`(base64 -d [^`]+)`", DOWNLOAD_CONTRACT)
    assert match is not None
    command = match.group(1).replace("<name>", "decoded")

    subprocess.run(command, shell=True, check=True, cwd=tmp_path)  # noqa: S602

    assert (tmp_path / "decoded.html").read_text(encoding="utf-8") == html
