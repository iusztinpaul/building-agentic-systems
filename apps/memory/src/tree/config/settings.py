import os
from typing import Literal
from urllib.parse import quote_plus

from pydantic import SecretStr, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_env_file = os.environ.get("ENV_FILE_PATH", ".env")


class MongoSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", env_file=_env_file, extra="ignore")

    # "mongodb" targets the local single-node replica set; "mongodb+srv"
    # targets an Atlas cluster (TLS implied, MONGO_PORT ignored — SRV URIs
    # forbid ports and directConnection).
    mongo_scheme: Literal["mongodb", "mongodb+srv"] = "mongodb"
    mongo_host: str = "localhost"
    mongo_port: int = 27017
    mongo_initdb_root_username: str = "tree"
    mongo_initdb_root_password: SecretStr = SecretStr("tree")
    mongo_initdb_database: str = "tree"
    mongot_port: int = 27028

    @computed_field
    @property
    def mongo_uri(self) -> SecretStr:
        """Connection string; credentials are written raw in ``.env``, escaped here."""

        username = quote_plus(self.mongo_initdb_root_username)
        password = quote_plus(self.mongo_initdb_root_password.get_secret_value())
        if self.mongo_scheme == "mongodb+srv":
            return SecretStr(
                f"mongodb+srv://{username}:{password}@{self.mongo_host}"
                f"/?retryWrites=true&w=majority"
            )
        return SecretStr(
            f"mongodb://{username}:{password}"
            f"@{self.mongo_host}:{self.mongo_port}"
            f"/?directConnection=true&authSource=admin"
        )

    def redacted_target(self) -> str:
        """Scheme + host (+ port for non-SRV) — never credentials."""

        if self.mongo_scheme == "mongodb+srv":
            return f"mongodb+srv://{self.mongo_host}"
        return f"mongodb://{self.mongo_host}:{self.mongo_port}"


class Settings(BaseSettings):
    """Credentials- and infrastructure-only settings.

    The project's split is:

    * **``.env`` / ``Settings``** — credentials (API keys) and per-environment
      infrastructure endpoints (Mongo host/port, Prefect URL). This module.
    * **``apps/memory/src/tree/config/default.yaml`` / ``app_config``** — behavior
      knobs (model names, chunk sizes, dedup thresholds, etc.). See
      :mod:`tree.config.app_config`.

    The rule is enforced by keeping behavior knobs out of this class.
    A new tunable goes in YAML + ``app_config.py``; a new credential or
    infra endpoint goes here and in ``.env.example``.

    See ``tracker/034-voyage-3-yaml-default.groomed.md`` for the migration
    that codified the split and the ``## Configuration`` section in
    ``CLAUDE.md``.
    """

    model_config = SettingsConfigDict(env_prefix="", env_file=_env_file, extra="ignore")

    mongo: MongoSettings = MongoSettings()
    google_api_key: SecretStr = SecretStr("")
    voyage_api_key: SecretStr = SecretStr("")
    openrouter_api_key: SecretStr = SecretStr("")
    # Modal **Proxy token** — the ONLY auth in front of every Embedding
    # catalog app, on all three Serving paths (ADR-009 §4). Minted in Modal ->
    # Settings -> Proxy Auth Tokens; the two halves are sent joined by a `.`
    # as `Authorization: Bearer <id>.<secret>`.
    modal_proxy_token_id: SecretStr = SecretStr("")
    modal_proxy_token_secret: SecretStr = SecretStr("")
    # OPTIONAL Hugging Face token (ADR-009 §9), the variable name
    # `huggingface_hub`, vLLM and SGLang read natively. A weight-DOWNLOAD
    # credential for private or gated repos, never serving auth; empty (the
    # default) is exactly today's behaviour for public repos, and nothing ever
    # requires it. One workspace credential, so it is not a catalog field.
    hf_token: SecretStr = SecretStr("")
    brightdata_api_key: SecretStr = SecretStr("")
    brightdata_unlocker_zone: str = ""
    brightdata_serp_zone: str = ""
    # Opik observability (monitoring only). `opik_workspace` is optional
    # (defaults to the API key's default workspace);
    opik_api_key: SecretStr = SecretStr("")
    opik_workspace: str = ""
    opik_project_name: str = "tree-memory"

    @field_validator("opik_project_name", mode="after")
    @classmethod
    def _blank_opik_project_uses_default(cls, value: str) -> str:
        """Treat ``OPIK_PROJECT_NAME=""`` as unset.

        Prefect-managed runs always set the env var from the
        ``tree_opik_project_name`` Variable, which may be seeded blank — an
        empty string would otherwise OVERRIDE the default and send traces to
        a nameless Opik project.
        """

        return value or cls.model_fields["opik_project_name"].default

    # Prefect Horizon (FastMCP Cloud) — the managed hosting for the
    # ``tree-memory`` MCP server. ``tree_memory_cloud_url`` is YOUR deployed
    # server endpoint (``https://<name>.fastmcp.app/mcp``). The server is
    # protected by Horizon Authentication (OAuth + org membership).
    # ``tree_memory_cloud_api_key`` is a personal Horizon API key (``fmcp_…``)
    # that :func:`tree.mcp.client.get_cloud_proxy` sends as a bearer token.
    tree_memory_cloud_url: str = ""
    tree_memory_cloud_api_key: SecretStr = SecretStr("")
    # Skip the index-bootstrap (ensure_indexes + live vector-index assertion)
    # in the MCP lifespan. On a serverless host (Prefect Horizon / Lambda) that
    # boot work — creating the Atlas vector index and polling mongot until it
    # syncs — can take minutes and blocks port readiness past the host's 60s
    # window, so the server never starts. Indexes are created by the indexing
    # pipeline; the MCP server only queries, so it can assume they exist. Set
    # MCP_SKIP_INDEX_BOOTSTRAP=true on Horizon. Local default keeps the
    # self-healing boot behaviour.
    mcp_skip_index_bootstrap: bool = False
    # Working directory for ephemeral ``.tree/`` data (deep-search session files,
    # rendered graph HTML). Empty (default) resolves to the project's
    # ``apps/memory/.tree`` (see :mod:`tree.config.paths`). On a serverless host
    # whose install dir is read-only (Prefect Horizon), set
    # ``TREE_WORKING_DIR=/tmp/.tree``.
    tree_working_dir: str = ""


settings = Settings()
