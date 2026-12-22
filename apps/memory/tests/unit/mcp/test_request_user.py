"""The **Request user** seam: one identifier source per transport.

The lookup runs against the real ``users`` collection of the unit-test
database; the HTTP request is the faked boundary.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from unittest.mock import MagicMock

import pytest
from beanie import PydanticObjectId
from starlette.requests import Request

from tree.entities.users import User
from tree.mcp.request_user import (
    ACTOR_EMAIL_HEADER,
    MISSING_ENV_MESSAGE,
    MISSING_HEADER_MESSAGE,
    USER_ENV_VAR,
    RequestUserError,
    resolve_request_user,
    unknown_identifier_message,
)


@pytest.fixture(autouse=True)
def _patched_request_user() -> None:
    """Override the package conftest's patch: this module tests the REAL seam."""

    return None


@pytest.fixture(autouse=True)
def _no_env_identifier(monkeypatch) -> None:
    """The Makefile exports ``.env``; start every test with the var unset."""

    monkeypatch.delenv(USER_ENV_VAR, raising=False)


@pytest.fixture
async def user_row() -> AsyncIterator[Callable[[str], PydanticObjectId]]:
    """Insert raw ``users`` rows (no ``after_insert`` hook); delete them after."""

    collection = User.get_pymongo_collection()
    inserted: list[PydanticObjectId] = []

    async def _insert(identifier: str) -> PydanticObjectId:
        user_id = PydanticObjectId()
        await collection.insert_one({"_id": user_id, "identifier": identifier})
        inserted.append(user_id)
        return user_id

    yield _insert

    await collection.delete_many({"_id": {"$in": inserted}})


@pytest.fixture
def http_headers(mocker) -> Callable[[dict[str, str]], None]:
    """Fake the current HTTP request with the given RAW headers.

    Patched at ``get_http_request`` — the call ``get_http_headers`` makes — so
    FastMCP's own lowercasing and filtering still run.
    """

    def _set(headers: dict[str, str]) -> None:
        raw = [(k.encode(), v.encode()) for k, v in headers.items()]
        request = Request({"type": "http", "headers": raw})
        mocker.patch(
            "fastmcp.server.dependencies.get_http_request", return_value=request
        )

    return _set


def _ctx(transport: str | None) -> MagicMock:
    ctx = MagicMock()
    ctx.transport = transport
    return ctx


def _email() -> str:
    return f"user-{uuid.uuid4().hex[:12]}@example.com"


async def test_stdio_resolves_the_env_identifier(monkeypatch, user_row) -> None:
    email = _email()
    user_id = await user_row(email)
    monkeypatch.setenv(USER_ENV_VAR, email)

    assert await resolve_request_user(_ctx("stdio")) == user_id


async def test_stdio_ignores_the_header(user_row, http_headers) -> None:
    email = _email()
    await user_row(email)
    http_headers({ACTOR_EMAIL_HEADER: email})

    with pytest.raises(RequestUserError) as raised:
        await resolve_request_user(_ctx("stdio"))

    assert str(raised.value) == MISSING_ENV_MESSAGE


@pytest.mark.parametrize("transport", ["streamable-http", "sse", None])
async def test_every_other_transport_resolves_the_actor_email_header(
    user_row, http_headers, transport: str | None
) -> None:
    email = _email()
    user_id = await user_row(email)
    http_headers({ACTOR_EMAIL_HEADER: email})

    assert await resolve_request_user(_ctx(transport)) == user_id


@pytest.mark.parametrize("transport", ["streamable-http", None])
async def test_every_other_transport_ignores_the_env_identifier(
    monkeypatch, user_row, transport: str | None
) -> None:
    """``None`` is what FastMCP answers outside a server context: never stdio."""

    email = _email()
    await user_row(email)
    monkeypatch.setenv(USER_ENV_VAR, email)

    with pytest.raises(RequestUserError) as raised:
        await resolve_request_user(_ctx(transport))

    assert str(raised.value) == MISSING_HEADER_MESSAGE


@pytest.mark.parametrize(
    "transport,message",
    [("stdio", MISSING_ENV_MESSAGE), ("streamable-http", MISSING_HEADER_MESSAGE)],
    ids=["stdio-env", "http-header"],
)
async def test_a_whitespace_only_identifier_is_missing(
    monkeypatch, http_headers, transport: str, message: str
) -> None:
    monkeypatch.setenv(USER_ENV_VAR, "   ")
    http_headers({ACTOR_EMAIL_HEADER: "   "})

    with pytest.raises(RequestUserError) as raised:
        await resolve_request_user(_ctx(transport))

    assert str(raised.value) == message


@pytest.mark.parametrize(
    "stored,sent",
    [
        ("paul-{}@example.com", " PAUL-{}@Example.COM "),
        ("Paul-{}@Example.com", "paul-{}@example.com"),
    ],
    ids=["sent-in-upper-case", "stored-in-mixed-case"],
)
async def test_the_lookup_ignores_case_and_surrounding_spaces(
    monkeypatch, user_row, stored: str, sent: str
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user_id = await user_row(stored.format(suffix))
    monkeypatch.setenv(USER_ENV_VAR, sent.format(suffix))

    assert await resolve_request_user(_ctx("stdio")) == user_id


@pytest.mark.parametrize(
    "stored,sent",
    [("aab-{}@x.com", "a+b-{}@x.com"), ("xbob-{}@x.comx", "bob-{}@x.com")],
    ids=["regex-metacharacters", "substring"],
)
async def test_the_lookup_matches_the_whole_literal_identifier(
    user_row, http_headers, stored: str, sent: str
) -> None:
    suffix = uuid.uuid4().hex[:8]
    await user_row(stored.format(suffix))
    http_headers({ACTOR_EMAIL_HEADER: sent.format(suffix)})

    with pytest.raises(RequestUserError) as raised:
        await resolve_request_user(_ctx("streamable-http"))

    assert str(raised.value) == unknown_identifier_message(sent.format(suffix))
