"""Data-source definitions and the loaders that build them from YAML or ``--uri``."""

import functools
import typing
from pathlib import Path
from typing import Annotated, Any, Literal, Union
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class SubstackRssSource(BaseModel):
    """A Substack feed. ``max_items`` keeps only its newest items, ``None`` all."""

    type: Literal["substack_rss"] = "substack_rss"
    uri: str = Field(min_length=1)
    max_items: int | None = Field(default=None, ge=1)


class SubstackArticleSource(BaseModel):
    """A Substack article, which may be on a custom domain."""

    type: Literal["substack_article"] = "substack_article"
    uri: str = Field(min_length=1)


class HuggingFaceDatasetSource(BaseModel):
    """A HuggingFace dataset, addressed by its ``namespace/name`` id.

    ``num_workers`` is the number of worker runs that split ``max_samples`` into
    disjoint windows. ``offset`` is the number of rows a window skips. The
    coordinator sets it at dispatch, so do not set it in YAML.

    ``extra="forbid"`` makes a misspelled key fail instead of being ignored.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["huggingface_dataset"] = "huggingface_dataset"
    uri: str = Field(min_length=1)
    max_samples: int = 10
    fetch_content: bool = False
    num_workers: int = Field(default=1, ge=1)
    offset: int | None = None


class YouTubeVideoSource(BaseModel):
    """A YouTube video URL or an 11-character video id."""

    type: Literal["youtube_video"] = "youtube_video"
    uri: str = Field(min_length=1)


class YouTubeRssSource(BaseModel):
    """A YouTube channel feed, ``youtube.com/feeds/videos.xml?channel_id=...``.

    ``max_items`` keeps only its newest items, ``None`` all.
    """

    type: Literal["youtube_rss"] = "youtube_rss"
    uri: str = Field(min_length=1)
    max_items: int | None = Field(default=None, ge=1)


class LocalFileSource(BaseModel):
    """A local file, ingested from disk by the offline data worker.

    ``uri`` is a filesystem path: absolute, or relative to the repo root (then the
    process cwd), resolved by :func:`resolve_local_file`. The worker reads the file
    and keys the Document on the RESOLVED absolute path, so one file has one
    natural key however the YAML spells it. Never inferred: a bare path in a source
    file needs ``type: local_file``.
    """

    type: Literal["local_file"] = "local_file"
    uri: str = Field(min_length=1)


class WebSource(BaseModel):
    type: Literal["web"] = "web"
    uri: str = Field(min_length=1)


SourceEntry = Annotated[
    Union[
        SubstackRssSource,
        SubstackArticleSource,
        HuggingFaceDatasetSource,
        YouTubeVideoSource,
        YouTubeRssSource,
        LocalFileSource,
        WebSource,
    ],
    Field(discriminator="type"),
]


_YOUTUBE_HOSTS: frozenset[str] = frozenset({"youtube.com", "m.youtube.com", "youtu.be"})


def _is_youtube_host(host: str) -> bool:
    return host in _YOUTUBE_HOSTS


def _is_substack_subdomain(host: str) -> bool:
    if not host:
        return False
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    return host == "substack.com" or host.endswith(".substack.com")


def _host_of(uri: str) -> str:
    """Return the host of ``uri`` without ``www.``.

    It is empty when ``uri`` has no host, such as a HuggingFace dataset id.
    """

    host = (urlparse(uri).netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _collect_typed_substack_hosts(raw_entries: list[Any]) -> set[str]:
    """Return the hosts of the entries typed as Substack.

    They identify the untyped entries on the same custom domain.
    """

    hosts: set[str] = set()
    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        entry_type = entry.get("type")
        if entry_type not in ("substack_rss", "substack_article"):
            continue
        uri = entry.get("uri")
        if not isinstance(uri, str):
            continue
        host = _host_of(uri)
        if host:
            hosts.add(host)
    return hosts


def _normalize_untyped_entry(
    entry: dict[str, Any], substack_hosts: set[str]
) -> dict[str, Any]:
    """Infer the ``type`` of an entry from its ``uri``.

    An entry without a string ``uri`` is returned unchanged, so that Pydantic
    reports the error.
    """

    uri = entry.get("uri")
    if not isinstance(uri, str):
        return entry

    parsed = urlparse(uri)
    host = _host_of(uri)
    path = parsed.path or ""
    query = parsed.query or ""

    if _is_youtube_host(host):
        if path == "/feeds/videos.xml" and "channel_id=" in query:
            return {**entry, "type": "youtube_rss"}
        if host == "youtu.be" or path == "/watch" or path.startswith("/shorts/"):
            return {**entry, "type": "youtube_video"}

    if _is_substack_subdomain(host) or (host and host in substack_hosts):
        inferred_type = "substack_article"
    else:
        inferred_type = "web"

    return {**entry, "type": inferred_type}


class SourcesConfig(BaseModel):
    sources: list[SourceEntry] = []

    @model_validator(mode="before")
    @classmethod
    def _normalize_untyped_sources(cls, data: Any) -> Any:
        """Infer the missing types before the discriminated union is validated.

        The files in ``sources/`` hold a bare list of entries, which is wrapped here.
        """

        if isinstance(data, list):
            data = {"sources": data}

        if not isinstance(data, dict):
            return data
        raw_sources = data.get("sources")
        if not isinstance(raw_sources, list):
            return data

        substack_hosts = _collect_typed_substack_hosts(raw_sources)

        normalized: list[Any] = []
        for entry in raw_sources:
            if isinstance(entry, dict) and "type" not in entry:
                normalized.append(_normalize_untyped_entry(entry, substack_hosts))
            else:
                normalized.append(entry)

        return {**data, "sources": normalized}


_PARENTS = Path(__file__).resolve().parents
_REPO_ROOT = _PARENTS[min(5, len(_PARENTS) - 1)]

BACKFILL_PATH = Path("sources/backfill.yaml")
LISTEN_PATH = Path("sources/listen.yaml")


def _source_type_literals() -> frozenset[str]:
    union = typing.get_args(SourceEntry)[0]
    return frozenset(
        variant.model_fields["type"].default for variant in typing.get_args(union)
    )


_SOURCE_TYPE_LITERALS = _source_type_literals()


def resolve_source_path(path: str | Path) -> Path:
    """Return the existing file for ``path``.

    A relative path is tried under the repository root and then under the working
    directory. The first covers a source checkout, where ``make`` runs from
    ``apps/memory``. The second covers a managed Prefect run, where ``tree`` is
    installed in site-packages and the working directory is the clone. So
    :data:`BACKFILL_PATH` and :data:`LISTEN_PATH` must stay relative.

    ``_REPO_ROOT`` is clamped because the Docker worker has fewer parent folders
    than a checkout.
    """

    candidate = Path(path)
    if candidate.is_absolute():
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Source file not found: {candidate}")

    repo_root_candidate = _REPO_ROOT / candidate
    if repo_root_candidate.is_file():
        return repo_root_candidate

    cwd_candidate = Path.cwd() / candidate
    if cwd_candidate.is_file():
        return cwd_candidate

    raise FileNotFoundError(
        f"Source file {str(path)!r} not found under the module-derived repo "
        f"root ({repo_root_candidate}) or the process cwd ({cwd_candidate})."
    )


def resolve_local_file(uri: str) -> Path:
    """Resolve a :class:`LocalFileSource` ``uri`` to an existing absolute file path.

    Same rules as a source-file path (absolute verbatim; relative → repo root, then
    cwd). Raises ``FileNotFoundError`` naming both attempted locations.
    """

    return resolve_source_path(uri).resolve()


def load_sources(paths: list[str | Path]) -> list[SourceEntry]:
    entries: list[SourceEntry] = []
    for path in paths:
        resolved = resolve_source_path(path)
        raw = yaml.safe_load(resolved.read_text()) or []
        config = SourcesConfig.model_validate(raw)
        entries.extend(config.sources)
    return entries


@functools.cache
def default_configured_sources() -> list[SourceEntry]:
    return load_sources([BACKFILL_PATH, LISTEN_PATH])


def parse_uri_token(token: str) -> tuple[str, str | None]:
    """Split a ``--uri`` token into its URI and its optional type.

    Only a known type after the last ``=`` is a type, so a URL such as
    ``videos.xml?channel_id=UC...`` stays whole.
    """

    uri, separator, suffix = token.rpartition("=")
    if separator and suffix in _SOURCE_TYPE_LITERALS:
        return uri, suffix
    return token, None


def build_uri_sources(specs: list[tuple[str, str | None]]) -> list[SourceEntry]:
    """Build the sources of ``(uri, type)`` pairs and infer the missing types.

    The pairs are validated together, because a typed Substack entry also decides
    the type of the untyped ones on its host.
    """

    raw = [
        {"uri": uri} if source_type is None else {"uri": uri, "type": source_type}
        for uri, source_type in specs
    ]
    config = SourcesConfig.model_validate({"sources": raw})

    hf_uris = [
        entry.uri
        for entry in config.sources
        if isinstance(entry, HuggingFaceDatasetSource)
    ]
    if hf_uris:
        raise ValueError(
            "huggingface_dataset sources cannot be built from a --uri token: "
            "HF ingest needs tuning fields (max_samples/fetch_content/"
            "num_workers). Define it in a YAML file (e.g. sources/backfill.yaml) "
            f"and use --source-file. Offending uri(s): {', '.join(hf_uris)}."
        )

    return list(config.sources)
