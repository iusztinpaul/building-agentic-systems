"""Unit tests for :class:`tree.config.settings.Settings`.

Post-#034 :class:`Settings` only carries credentials and infrastructure
endpoints; behaviour knobs live in the YAML typed by
:mod:`tree.config.app_config`.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from tree.config.settings import MongoSettings, Settings


class TestSettingsSmoke:
    def test_settings_singleton_imports(self) -> None:
        from tree.config.settings import settings

        assert settings is not None
        # Mongo URI computed field is the load-bearing helper for every
        # init_mongodb() caller in the project. The operator env may point
        # at local Mongo ("mongodb") or Atlas ("mongodb+srv") — both are valid.
        uri = settings.mongo.mongo_uri.get_secret_value()
        assert uri.startswith(("mongodb://", "mongodb+srv://"))
        assert "@" in uri  # creds in URI


class TestSettingsCredentialsOnlySurface:
    """:class:`Settings` carries credentials + infra only.

    Pinning the surface guards against future drift: any reintroduction
    of a behavior knob on ``Settings`` would re-open the
    two-sources-of-truth bug #034 was filed to close.
    """

    def test_settings_surface_is_locked_down(self) -> None:
        """The Settings model exposes a closed set of fields.

        Future maintainers who try to add ``Settings.something_threshold``
        will fail this assertion and be redirected to the YAML.
        """

        # ``model_fields`` is the canonical Pydantic surface declaration.
        fields = set(Settings.model_fields.keys())

        # Assert — exactly the credential + infra fields, nothing else.
        # Opik credentials (api key, workspace, project name) are infra/creds
        # too — they belong here, not in the YAML behavior config.
        assert fields == {
            "mongo",
            "google_api_key",
            "voyage_api_key",
            # Modal Proxy token — the ONLY auth in front of every Embedding
            # catalog app, on every Serving path; it retired the engine-level
            # key this set used to carry. Plus the OPTIONAL Hugging Face
            # weight-download token for private or gated repos — credentials,
            # so never YAML (ADR-009 §4/§9).
            "modal_proxy_token_id",
            "modal_proxy_token_secret",
            "hf_token",
            "brightdata_api_key",
            "brightdata_unlocker_zone",
            "brightdata_serp_zone",
            "opik_api_key",
            "opik_workspace",
            "opik_project_name",
            # Prefect Horizon (FastMCP Cloud) deployment endpoint + the
            # serverless fast-boot toggle — infra config, not behaviour knobs.
            "tree_memory_cloud_url",
            "mcp_skip_index_bootstrap",
            # Ephemeral ``.tree/`` working-dir location (path/infra, not a
            # behaviour knob) — ``/tmp/.tree`` on the read-only serverless host.
            "tree_working_dir",
        }


class TestOpikProjectName:
    def test_blank_env_value_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Arrange: Prefect-managed runs always set OPIK_PROJECT_NAME from a
        # Variable that may be seeded blank — it must not override the default.
        monkeypatch.setenv("OPIK_PROJECT_NAME", "")

        settings = Settings()

        assert settings.opik_project_name == "tree-memory"

    def test_explicit_env_value_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OPIK_PROJECT_NAME", "my-project")

        settings = Settings()

        assert settings.opik_project_name == "my-project"


class TestMongoUriScheme:
    def test_scheme_field_defaults_to_local_mongodb(self) -> None:
        # Assert: the declared default targets the local replica set. Checked
        # on the field (not an instance) so the operator's MONGO_SCHEME env
        # cannot leak into the assertion.
        assert MongoSettings.model_fields["mongo_scheme"].default == "mongodb"

    def test_mongodb_scheme_builds_direct_connection_uri(self) -> None:
        # Arrange: scheme passed explicitly — instances read the operator's
        # env (e.g. MONGO_SCHEME=mongodb+srv with an Atlas .env) otherwise.
        mongo = MongoSettings(
            mongo_scheme="mongodb",
            mongo_host="localhost",
            mongo_port=27017,
            mongo_initdb_root_username="tree",
            mongo_initdb_root_password=SecretStr("tree"),
        )

        uri = mongo.mongo_uri.get_secret_value()

        assert uri == (
            "mongodb://tree:tree@localhost:27017/?directConnection=true&authSource=admin"
        )

    def test_srv_scheme_builds_atlas_uri_without_port_or_direct_connection(
        self,
    ) -> None:
        mongo = MongoSettings(
            mongo_scheme="mongodb+srv",
            mongo_host="tree.example.mongodb.net",
            mongo_port=27017,
            mongo_initdb_root_username="atlas_user",
            mongo_initdb_root_password=SecretStr("atlas_pwd"),
        )

        uri = mongo.mongo_uri.get_secret_value()

        assert uri == (
            "mongodb+srv://atlas_user:atlas_pwd@tree.example.mongodb.net/?retryWrites=true&w=majority"
        )

    def test_unknown_scheme_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="mongo_scheme"):
            MongoSettings(mongo_scheme="postgres")


class TestRedactedTarget:
    """The ONE spelling of "which Mongo am I pointed at" (check-db, reset-mode)."""

    def test_srv_target_is_scheme_and_host_without_port(self) -> None:
        mongo = MongoSettings(
            mongo_scheme="mongodb+srv",
            mongo_host="tree.example.mongodb.net",
            mongo_port=27017,
            mongo_initdb_root_username="atlas_user",
            mongo_initdb_root_password=SecretStr("atlas_pwd"),
        )

        target = mongo.redacted_target()

        assert target == "mongodb+srv://tree.example.mongodb.net"
        assert "atlas_pwd" not in target
        assert "atlas_user" not in target

    def test_plain_target_is_scheme_host_and_port_without_credentials(self) -> None:
        mongo = MongoSettings(
            mongo_scheme="mongodb",
            mongo_host="localhost",
            mongo_port=27017,
            mongo_initdb_root_username="tree",
            mongo_initdb_root_password=SecretStr("s3cret"),
        )

        target = mongo.redacted_target()

        assert target == "mongodb://localhost:27017"
        assert "s3cret" not in target
