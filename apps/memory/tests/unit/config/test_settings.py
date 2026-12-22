import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr
from pymongo.uri_parser import parse_uri

from tree.config.settings import MongoSettings, Settings


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", Settings.model_fields["opik_project_name"].default),
        ("my-project", "my-project"),
    ],
)
def test_a_blank_opik_project_name_counts_as_unset(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: str
) -> None:
    """Managed runs always set the variable, sometimes to an empty string."""

    monkeypatch.setenv("OPIK_PROJECT_NAME", value)

    assert Settings().opik_project_name == expected


@pytest.mark.parametrize(
    ("scheme", "host", "uri", "redacted"),
    [
        pytest.param(
            "mongodb",
            "localhost",
            "mongodb://operator:s3cret@localhost:27017"
            "/?directConnection=true&authSource=admin",
            "mongodb://localhost:27017",
            id="local",
        ),
        pytest.param(
            "mongodb+srv",
            "tree.example.mongodb.net",
            "mongodb+srv://operator:s3cret@tree.example.mongodb.net"
            "/?retryWrites=true&w=majority",
            "mongodb+srv://tree.example.mongodb.net",
            id="atlas",
        ),
    ],
)
def test_each_scheme_builds_its_uri_and_a_target_without_credentials(
    scheme: str, host: str, uri: str, redacted: str
) -> None:
    mongo = MongoSettings(
        mongo_scheme=scheme,
        mongo_host=host,
        mongo_port=27017,
        mongo_initdb_root_username="operator",
        mongo_initdb_root_password=SecretStr("s3cret"),
    )

    assert mongo.mongo_uri.get_secret_value() == uri
    assert mongo.redacted_target() == redacted


@given(
    username=st.text(alphabet="ab@:/?#%+ é", min_size=1, max_size=8),
    password=st.text(alphabet="ab@:/?#%+ é", min_size=1, max_size=8),
)
def test_any_credentials_reach_the_driver_unchanged(
    username: str, password: str
) -> None:
    mongo = MongoSettings(
        mongo_scheme="mongodb",
        mongo_host="localhost",
        mongo_port=27017,
        mongo_initdb_root_username=username,
        mongo_initdb_root_password=SecretStr(password),
    )

    parsed = parse_uri(mongo.mongo_uri.get_secret_value())

    assert (parsed["username"], parsed["password"]) == (username, password)
    assert parsed["nodelist"] == [("localhost", 27017)]
