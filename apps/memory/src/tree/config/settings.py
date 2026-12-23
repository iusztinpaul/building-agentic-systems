import os
from typing import Literal
from urllib.parse import quote_plus

from pydantic import SecretStr, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_env_file = os.environ.get("ENV_FILE_PATH", ".env")


class MongoSettings(BaseSettings):
    """Connection settings of MongoDB.

    ``mongodb`` targets the local single-node replica set and ``mongodb+srv`` an
    Atlas cluster. ``mongodb+srv`` ignores ``mongo_port``, because an SRV URI
    forbids a port.
    """

    model_config = SettingsConfigDict(env_prefix="", env_file=_env_file, extra="ignore")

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
        """Connection string. ``.env`` holds the raw credentials, so they are escaped here."""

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
        """Return the connection target without credentials."""

        if self.mongo_scheme == "mongodb+srv":
            return f"mongodb+srv://{self.mongo_host}"
        return f"mongodb://{self.mongo_host}:{self.mongo_port}"


class Settings(BaseSettings):
    """Credentials and infrastructure endpoints. ``.env.example`` explains them.

    Behaviour knobs belong in ``default.yaml`` and :mod:`tree.config.app_config`.
    """

    model_config = SettingsConfigDict(env_prefix="", env_file=_env_file, extra="ignore")

    mongo: MongoSettings = MongoSettings()
    google_api_key: SecretStr = SecretStr("")
    voyage_api_key: SecretStr = SecretStr("")
    openrouter_api_key: SecretStr = SecretStr("")
    modal_proxy_token_id: SecretStr = SecretStr("")
    modal_proxy_token_secret: SecretStr = SecretStr("")
    hf_token: SecretStr = SecretStr("")
    brightdata_api_key: SecretStr = SecretStr("")
    brightdata_unlocker_zone: str = ""
    brightdata_serp_zone: str = ""
    opik_api_key: SecretStr = SecretStr("")
    opik_workspace: str = ""
    opik_project_name: str = "tree-memory"

    @field_validator("opik_project_name", mode="after")
    @classmethod
    def _blank_opik_project_uses_default(cls, value: str) -> str:
        """Treat ``OPIK_PROJECT_NAME=""`` as unset.

        Managed Prefect runs always set the variable, and it can be blank. An empty name
        would send the traces to a nameless Opik project.
        """

        return value or cls.model_fields["opik_project_name"].default

    tree_memory_cloud_url: str = ""
    tree_memory_cloud_api_key: SecretStr = SecretStr("")
    mcp_skip_index_bootstrap: bool = False
    tree_working_dir: str = ""


settings = Settings()
