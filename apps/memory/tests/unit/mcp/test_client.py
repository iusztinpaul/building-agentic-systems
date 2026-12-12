"""``get_cloud_client()`` targets Horizon, where the gateway owns identity.

The client sends NO ``horizon-*`` header: the gateway injects the verified
``horizon-actor-email`` after Horizon authentication (and strips any
client-supplied one), so a header set here would at best be dropped.
"""

import json
from pathlib import Path

import pytest
from fastmcp.client.auth.oauth import OAuth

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


@pytest.mark.parametrize("config", [".mcp.json", ".pi/mcp.json"])
def test_client_configs_read_the_deployed_server_from_env_prod(config: str) -> None:
    repo_root = Path(__file__).resolve().parents[5]
    servers = json.loads((repo_root / config).read_text())["mcpServers"]
    args = servers["tree-memory"]["args"]

    assert args[args.index("--env-file") + 1] == ".env.prod"
    assert '"$TREE_MEMORY_CLOUD_URL"' in args[-1]
    assert "fastmcp.app" not in json.dumps(servers)
