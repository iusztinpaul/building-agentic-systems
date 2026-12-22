"""How the clients of the cloud ``tree-memory`` server sign in."""

import pytest
from fastmcp.client.auth.oauth import OAuth
from pydantic import SecretStr

from tree.config.settings import settings
from tree.mcp import client as client_module

_URL = "https://reader-tree.fastmcp.app/mcp"


@pytest.fixture(autouse=True)
def cloud_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tree_memory_cloud_url", _URL)


@pytest.mark.filterwarnings("ignore:Using in-memory token storage:UserWarning")
def test_cloud_client_signs_in_with_oauth_at_the_configured_url() -> None:
    transport = client_module.get_cloud_client().transport

    assert transport.url == _URL
    assert isinstance(transport.auth, OAuth)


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
