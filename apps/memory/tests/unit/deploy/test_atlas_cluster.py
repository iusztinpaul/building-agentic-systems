import importlib.util
import pathlib
import sys

import pytest

_SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "deploy" / "atlas_cluster.py"
_spec = importlib.util.spec_from_file_location("atlas_cluster", _SCRIPT)
_module = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
assert _spec is not None and _spec.loader is not None
sys.modules["atlas_cluster"] = _module
_spec.loader.exec_module(_module)

ClusterSpec = _module.ClusterSpec


def _region_config(tier: str) -> dict:
    spec = ClusterSpec(tier=tier, provider="AWS", region="US_EAST_1")
    (replication,) = spec.create_body()["replicationSpecs"]
    (region,) = replication["regionConfigs"]
    return region


@pytest.mark.parametrize("tier", ["Free", "M0"])
def test_a_free_cluster_is_requested_as_a_tenant_of_the_cloud(tier: str) -> None:
    region = _region_config(tier)

    assert region["providerName"] == "TENANT"
    assert region["backingProviderName"] == "AWS"
    assert region["electableSpecs"] == {"instanceSize": "M0"}


def test_a_dedicated_cluster_is_requested_from_the_cloud_directly() -> None:
    region = _region_config("M10")

    assert region["providerName"] == "AWS"
    assert "backingProviderName" not in region
    assert region["electableSpecs"] == {"instanceSize": "M10", "nodeCount": 3}


def test_the_seeded_database_user_gets_read_write_only() -> None:
    body = ClusterSpec(db_username="tree_user", db_password="secret").db_user_body()

    assert (body["username"], body["password"]) == ("tree_user", "secret")
    assert [role["roleName"] for role in body["roles"]] == ["readWriteAnyDatabase"]
