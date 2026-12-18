"""``get_cloud_client()`` targets Horizon, where the gateway owns identity.

The client sends NO ``horizon-*`` header: the gateway injects the verified
``horizon-actor-email`` after Horizon authentication (and strips any
client-supplied one), so a header set here would at best be dropped.
"""

import json
from pathlib import Path

import pytest
from fastmcp.client.auth.oauth import OAuth
from pydantic import SecretStr

from tree.config.settings import settings
from tree.mcp import client as client_module

_URL = "https://reader-tree.fastmcp.app/mcp"


@pytest.fixture(autouse=True)
def cloud_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tree_memory_cloud_url", _URL)


def test_cloud_client_authenticates_with_horizon_oauth(mocker) -> None:
    client_cls = mocker.patch.object(client_module, "Client")

    client_module.get_cloud_client()

    client_cls.assert_called_once_with(_URL, auth="oauth")


@pytest.mark.filterwarnings("ignore:Using in-memory token storage:UserWarning")
def test_cloud_client_sends_no_horizon_header() -> None:
    transport = client_module.get_cloud_client().transport

    assert isinstance(transport.auth, OAuth)
    assert not [
        name for name in transport.headers if name.lower().startswith("horizon-")
    ]


def test_cloud_client_requires_the_readers_own_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tree_memory_cloud_url", "")

    with pytest.raises(ValueError, match="TREE_MEMORY_CLOUD_URL"):
        client_module.get_cloud_client()


def test_cloud_proxy_signs_in_with_the_api_key(
    mocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tree_memory_cloud_api_key", SecretStr("fmcp_reader"))
    client_cls = mocker.patch.object(client_module, "Client")
    mocker.patch.object(client_module, "create_proxy")

    client_module.get_cloud_proxy()

    client_cls.assert_called_once_with(_URL, auth="fmcp_reader")


def test_cloud_proxy_requires_the_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tree_memory_cloud_api_key", SecretStr(""))

    with pytest.raises(ValueError, match="TREE_MEMORY_CLOUD_API_KEY"):
        client_module.get_cloud_proxy()


def _servers(config: str) -> dict[str, dict]:
    repo_root = Path(__file__).resolve().parents[5]
    return json.loads((repo_root / config).read_text())["mcpServers"]


@pytest.mark.parametrize("config", [".mcp.json", ".pi/mcp.json"])
def test_clients_have_one_tree_memory_server_picked_by_env_target(
    config: str,
) -> None:
    """One launcher entry serves both targets, so no client sees two servers."""

    servers = _servers(config)

    assert [name for name in servers if name.startswith("tree-memory")] == [
        "tree-memory"
    ]
    assert servers["tree-memory"]["args"] == ["scripts/mcp_tree_memory.sh"]
