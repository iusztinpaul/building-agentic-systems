from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from beanie import Document as BeanieDocument
from beanie import Link, PydanticObjectId
from pydantic import AwareDatetime, Field, field_validator
from pymongo import IndexModel

_TRACKING_PARAM_PREFIXES: tuple[str, ...] = ("utm_",)
_TRACKING_PARAMS: frozenset[str] = frozenset(
    {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "si"}
)


def clean_source_uri(source_uri: str) -> str:
    """Reduce an ``http(s)`` URI to the clean form stored as ``source_uri``.

    The kept query parameters stay byte-identical and in order. Any other
    scheme is returned unchanged, because a file name may contain ``#``.

    e.g. ``https://X.com/Post?utm_source=x&id=7#top`` -> ``https://x.com/Post?id=7``
    """

    parts = urlsplit(source_uri.strip())
    if parts.scheme.lower() not in {"http", "https"}:
        return source_uri

    query = "&".join(
        pair
        for pair in parts.query.split("&")
        if pair and not _is_tracking_param(pair.split("=", 1)[0])
    )
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path, query, "")
    )


def _is_tracking_param(key: str) -> bool:
    """Tell whether ``key`` only tracks how a link was shared.

    A key that identifies the page, such as YouTube ``v`` or Hacker News
    ``id``, must not match. Dropping it would merge different documents.
    """

    key = key.lower()
    return key in _TRACKING_PARAMS or key.startswith(_TRACKING_PARAM_PREFIXES)


class SourceType(StrEnum):
    SUBSTACK = "substack"
    HUGGINGFACE = "huggingface"
    LATENT = "latent"
    FILE = "file"
    CONVERSATION = "conversation"
    WEB = "web"
    YOUTUBE = "youtube"


class Document(BeanieDocument):
    """A source document of one user.

    ``source_type`` is not part of the unique key, because an upgrade of a
    ``latent`` row rewrites it. ``ingest_error`` has the form
    ``"<code>: <message>"``, never a raw exception. A row that carries it has
    no ``content``, so extraction skips it.
    """

    source_type: SourceType
    source_uri: str
    user_id: PydanticObjectId
    title: str | None = None
    summary: str | None = None
    content: str | None = None
    authors: list[str] = []
    date: AwareDatetime | None = None
    references: list[Link["Document"]] = []
    metadata: dict[str, Any] = Field(default_factory=dict)
    ingest_error: str | None = None

    @field_validator("source_uri")
    @classmethod
    def _clean_source_uri(cls, value: str) -> str:
        """Store the clean form.

        A lookup must also pass its URI through :func:`clean_source_uri`, or it
        misses the row.
        """

        return clean_source_uri(value)

    class Settings:
        name = "documents"
        indexes = [
            IndexModel(
                [("user_id", 1), ("source_uri", 1)],
                unique=True,
                name="user_source_uri_unique",
            ),
        ]
