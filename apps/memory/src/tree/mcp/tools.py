"""MCP tools that work in both **Memory mode**s.

``search_memory`` and ``visualize_memory_structure`` are registered here only
in ``rag`` mode. ``tree.mcp.graph_tools`` holds their ``graphrag`` versions,
which take graph parameters that a ``rag`` server would have to ignore.

Every tool resolves the **Request user**, even one that does not need it, so a
misconfigured client fails on its first call. ``search_web`` does all its
checks first, because each search costs a Bright Data credit.
"""

import asyncio
import json
import logging
from typing import Any, Literal

import httpx
from beanie import PydanticObjectId
from fastmcp import Context
from fastmcp.tools import ToolResult
from prefect.exceptions import ObjectNotFound, PrefectHTTPStatusError
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from tree.config.app_config import app_config
from tree.config.constants import (
    TAGS_INGESTION_MCP,
    TAGS_MCP,
    TAGS_RETRIEVAL_MCP,
)
from tree.data.online_pipeline import (
    ConversationSource,
    FileSource,
    UrlSource,
)
from tree.data.web.web_scrape import (
    DEFAULT_MAX_CHARS as _SCRAPE_DEFAULT_MAX_CHARS,
)
from tree.data.web.web_scrape import (
    MAX_URLS_PER_CALL as _SCRAPE_MAX_URLS_PER_CALL,
)
from tree.data.web.web_scrape import (
    scrape_one as _scrape_one,
)
from tree.data.web.web_serp import BrightDataCooldownError
from tree.data.web.web_serp import search as web_search
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.mcp import request_user
from tree.mcp.server import MEMORY_MODE, mcp

from tree.mcp.graph_download import _ORDER_ADJECTIVE, _graph_tool_result
from tree.memory.clustering.store import load_embedding_map, load_query_map
from tree.memory.rag.retrieval import retrieve_parents
from tree.memory.rag.search import SearchUnavailableError
from tree.memory.rag.structure import (
    EMPTY_MEMORY_MESSAGE,
    NO_RESULTS_MESSAGE,
    fetch_rag_structure,
    fetch_retrieval_structure,
)
from tree.memory.visualize.embeddings import (
    NO_EMBEDDINGS_MESSAGE,
    to_embedding_map_payload,
    to_query_map_payload,
    unclustered_warning,
)
from tree.memory.visualize.graph import to_graph_payload
from tree.models.exceptions import ModelError
from tree.offline import trigger_url_batch_ingest as _trigger_url_batch_ingest
from tree.online import dispatch_online_pipeline
from tree.observability import (
    track,
    update_current_trace,
)

logger = logging.getLogger(__name__)


_RETRIEVAL_UNAVAILABLE = (SearchUnavailableError, PyMongoError, ModelError)


class ToolErrorEnvelope(BaseModel):
    """The **Tool error envelope** that every MCP tool answers a failure with.

    ``retryable`` is true when the same call can succeed later. It is false when
    the caller must change the input or stop.
    """

    error_type: str = Field(description="Stable machine code, e.g. invalid_input.")
    retryable: bool = Field(description="True iff the SAME call may succeed later.")
    message: str = Field(description="One human-readable sentence for the model.")


def tool_error(error_type: str, message: str, *, retryable: bool) -> str:
    """Build the **Tool error envelope** as the JSON string a tool returns.

    ``search_unavailable`` means that retrieval is down. ``storage_unavailable``
    means that MongoDB is unreachable outside retrieval.
    """

    return ToolErrorEnvelope(
        error_type=error_type, retryable=retryable, message=message
    ).model_dump_json()


STORAGE_UNAVAILABLE_MESSAGE = "memory store unreachable — try again"

BLANK_QUERY_MESSAGE = "query must not be empty"

DEPLOYMENT_MISSING_MESSAGE = (
    "The 'online-pipeline/online-pipeline' deployment is not registered "
    "on the Prefect API — run `make memory-serve-workflows` (local) or "
    "deploy it, then retry."
)


def storage_error(tool: str, exc: Exception) -> str:
    logger.exception("%s failed: memory store unreachable: %s", tool, exc)
    return tool_error(
        "storage_unavailable", STORAGE_UNAVAILABLE_MESSAGE, retryable=True
    )


def _http_retryable(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def internal_error(tool: str, exc: Exception) -> str:
    """Answer an unexpected exception with an envelope.

    An exception that reaches FastMCP becomes a protocol error, which gives the
    model nothing to act on. The envelope is not retryable, because an unexpected
    exception is a bug and the model must not loop on it.
    """

    logger.exception("%s failed: %s", tool, exc)
    return tool_error("internal_error", f"{tool} failed: {exc}", retryable=False)


def _prefect_status_error(exc: PrefectHTTPStatusError) -> str:
    """Map an HTTP error of the Prefect API to an envelope.

    Only an operator can fix a rejected key or a missing deployment. The
    ``internal_error`` message names only the status, because ``str(exc)`` holds
    the ids of the Prefect Cloud account and workspace.
    """

    status = exc.response.status_code
    logger.exception(
        "Prefect API answered HTTP %d while dispatching the ingest", status
    )
    if status in (401, 403):
        return tool_error(
            "configuration_error",
            f"Prefect API rejected the request (HTTP {status}): PREFECT_API_KEY is "
            "invalid or expired for the workspace at PREFECT_API_URL — rotate the "
            "key in Prefect Cloud, update this server's environment (Horizon: "
            "Settings → Environment, then redeploy) and retry.",
            retryable=False,
        )
    if status == 404:
        return tool_error(
            "configuration_error", DEPLOYMENT_MISSING_MESSAGE, retryable=False
        )
    if _http_retryable(status):
        return tool_error(
            "pipeline_unavailable",
            f"Prefect API answered HTTP {status} — try again",
            retryable=True,
        )
    return tool_error(
        "internal_error",
        f"Prefect API answered HTTP {status} while dispatching the ingest",
        retryable=False,
    )


def _retrieval_error(tool: str, exc: Exception) -> str:
    """Map a retrieval failure to an envelope.

    A search leg handles its own embedding failure. ``ModelError`` is still caught
    here, because ``query_memory`` embeds outside a search leg.
    """

    if isinstance(exc, _RETRIEVAL_UNAVAILABLE):
        logger.exception("%s failed: %s", tool, exc)
        return tool_error(
            "search_unavailable",
            f"Memory search is temporarily unavailable: {exc}",
            retryable=True,
        )
    return internal_error(tool, exc)


REQUEST_USER_ERRORS = (request_user.RequestUserError, PyMongoError)


def request_user_error(tool: str, exc: Exception) -> str:
    """Map a failed **Request user** lookup to an envelope.

    A ``RequestUserError`` is not retryable, because the call fails until the
    client config or the ``users`` collection changes.
    """

    if isinstance(exc, request_user.RequestUserError):
        return tool_error("configuration_error", str(exc), retryable=False)
    return storage_error(tool, exc)


def _set_retrieval_thread(
    ctx: Context, tool: str, *, user_id: PydanticObjectId
) -> None:
    """Group the tool's Opik trace under the server's ``thread_id``.

    Errors are swallowed, because telemetry must never break a tool.
    """

    try:
        lc = ctx.lifespan_context
        update_current_trace(
            thread_id=lc.get("thread_id"),
            metadata={"user_id": str(user_id), "tool": tool},
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik retrieval-thread tagging no-op: %s", exc)


@track(tags=TAGS_RETRIEVAL_MCP, name="search_memory", create_duplicate_root_span=False)
async def search_memory(query: str, ctx: Context, top_k: int = 10) -> str:
    """Hybrid (vector + text) search over child chunks, returning the distinct
    parent chunks with their document metadata.

    Children are the small embedded search units; parents are what you read.
    The answer is one JSON object —
    ``{"parents": [...], "outcome": "found" | "nothing_found", "search_mode":
    "hybrid" | "text_only" | "vector_only"}``, best match first — where each
    parent carries its ``content``, its ``heading_path``, the ``document`` it
    came from (title, source_uri, date) and the ``matched_children`` that made
    it rank, so you can quote the passage that actually matched.

    ``outcome`` is ``nothing_found`` when an empty memory or an off-topic query
    left no hit above either search leg's relevance bar — say so instead of
    quoting unrelated passages. ``search_mode`` is ``hybrid`` when both search legs answered;
    ``text_only`` / ``vector_only`` means one leg was unavailable, so these
    results may be incomplete — worth one caveat line.

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true. A blank query is ``invalid_input`` (not retryable)
    rather than the embedding provider's raw ``400 Input cannot contain empty
    strings``; an unreachable index or provider is ``search_unavailable``
    (retryable) — a JSON answer, never a protocol error.

    Args:
        query: Search query text.
        top_k: Maximum number of parent chunks to return (default 10).
    """

    if not query.strip():
        return tool_error("invalid_input", BLANK_QUERY_MESSAGE, retryable=False)

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("search_memory", exc)
    _set_retrieval_thread(ctx, "search_memory", user_id=user_id)
    lc = ctx.lifespan_context
    try:
        result = await retrieve_parents(
            client=lc["client"],
            database=lc["database"],
            query=query,
            embedding_model=lc["embedding_model"],
            user_id=user_id,
            top_k=top_k,
        )
    except Exception as exc:  # noqa: BLE001
        return _retrieval_error("search_memory", exc)
    return result.model_dump_json(indent=2)


if MEMORY_MODE == "rag":
    mcp.tool(search_memory)


@track(
    tags=TAGS_RETRIEVAL_MCP,
    name="visualize_memory_structure",
    create_duplicate_root_span=False,
)
async def visualize_memory_structure(
    ctx: Context,
    query: str = "",
    top_k: int = 10,
    max_docs: int | None = None,
) -> str | ToolResult:
    """Show how the memory is organised: every document and the chunks it was
    split into, as an interactive tree (document → parent chunk → child chunk).
    Use when the user wants to *see* the memory's structure rather than read
    passages. There are no entities or relations in this memory — only
    documents and their chunks.

    With a ``query``, the view narrows to the passages that matched: the
    retrieved parent chunks, their documents and only the child chunks that
    matched (not every child of the parent), ranked by
    relevance (the ``Documents`` slider shows every match by default). With NO
    query (the default), it draws the 250 most-recent documents; the slider
    shows 100 of them and reveals the rest. A query that matches nothing, or an empty
    memory, answers a plain sentence instead of a picture.

    The view is rendered as a self-contained HTML file: the result carries a
    ``graphs://<name>.html.gz`` resource link that expires after a few
    minutes (and, on a local stdio server, the file path too) — do NOT
    re-author the HTML yourself. If a local path is given just share it.
    Read the linked
    `graphs://…html.gz` resource — an `application/gzip` blob: write its
    base64 `blob` to a file and run
    `base64 -d < blob.b64 | gunzip > <name>.html` (Python:
    `gzip.decompress(base64.b64decode(blob))`), then open the `.html` in a
    browser.

    Args:
        query: Search query text — narrows the view to the matching passages.
            Omit (empty) to draw the whole memory.
        top_k: Number of parent chunks to retrieve (default 10). Ignored with
            no query.
        max_docs: With no ``query``: how many most-recent documents to embed
            (default from config, 250); the view shows the 100 most recent and
            a slider reveals the rest. Ignored with a ``query``.

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true.
    """

    if max_docs is not None and max_docs < 1:
        return tool_error("invalid_input", "max_docs must be ≥ 1", retryable=False)
    if top_k is not None and top_k < 1:
        return tool_error("invalid_input", "top_k must be ≥ 1", retryable=False)

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("visualize_memory_structure", exc)
    _set_retrieval_thread(ctx, "visualize_memory_structure", user_id=user_id)
    lc = ctx.lifespan_context
    query = query.strip()
    try:
        if query:
            retrieval = await retrieve_parents(
                client=lc["client"],
                database=lc["database"],
                query=query,
                embedding_model=lc["embedding_model"],
                user_id=user_id,
                top_k=top_k,
            )
            if retrieval.outcome == "nothing_found" or not retrieval.parents:
                return NO_RESULTS_MESSAGE.format(query=query)
            result = await fetch_retrieval_structure(
                lc["client"], lc["database"], user_id, retrieval
            )
            label = repr(query)
        else:
            result = await fetch_rag_structure(
                lc["client"], lc["database"], user_id, max_docs=max_docs
            )
            label = "your full memory"
    except Exception as exc:  # noqa: BLE001
        return _retrieval_error("visualize_memory_structure", exc)

    if not result.nodes:
        return EMPTY_MEMORY_MESSAGE

    payload = to_graph_payload(
        result, document_order="relevance" if query else "recency"
    )
    counts = f"{len(payload['nodes'])} nodes, {len(payload['edges'])} edges"
    documents = payload["controls"].get("documents")
    if documents:
        counts = (
            f"{documents['shown']} of {documents['total']} "
            f"{_ORDER_ADJECTIVE[documents['order']]} documents "
            f"shown by default, {counts}"
        )
    summary = (
        "Memory structure (rag: document → parent chunk → child chunk) for "
        f"{label}: {counts}"
    )
    return await _graph_tool_result(
        ctx,
        payload,
        summary,
        user_id=user_id,
        query=query or "structure",
    )


if MEMORY_MODE == "rag":
    mcp.tool(visualize_memory_structure)


@mcp.tool
@track(
    tags=TAGS_RETRIEVAL_MCP,
    name="visualize_memory_embeddings",
    create_duplicate_root_span=False,
)
async def visualize_memory_embeddings(
    ctx: Context,
    query: str = "",
    top_k: int = 10,
    hulls: bool = False,
) -> str | ToolResult:
    """Show the memory's embedding space as a 2D map: the child chunks of the
    250 most-recent documents are plotted as points, coloured by their cluster
    from the latest clustering run (UMAP), with a plain "Cluster N" label per
    cluster (N = size rank; there are no topic names); the legend counts the
    whole run, and the summary says how many chunks are shown ("N of M chunks
    (the 250 most-recent of D documents)"). Use when the user wants to *see*
    how the memory is organised. ``hulls=true`` outlines each cluster. The
    clustering runs nightly and on demand; chunks it has not placed yet are
    left off and the answer starts with an "x/y chunks don’t have a 2D
    embedding" warning — with no clustering run at all, that warning IS the
    answer (there is nothing to draw).

    With a ``query``, only the child chunks a hybrid (vector + text)
    child-chunk search matched are drawn, at the clustering run's UMAP
    coordinates, no cluster colours — so the view shows where the matches sit
    in the topic map's space; matched chunks without coordinates raise the
    same warning. ``hulls`` is ignored with a query. A query that matches
    nothing answers a plain sentence
    instead.

    The view is rendered as a self-contained HTML file: the result carries a
    ``graphs://<name>.html.gz`` resource link that expires after a few
    minutes (and, on a local stdio server, the file path too) — do NOT
    re-author the HTML yourself. If a local path is given just share it.
    Read the linked
    `graphs://…html.gz` resource — an `application/gzip` blob: write its
    base64 `blob` to a file and run
    `base64 -d < blob.b64 | gunzip > <name>.html` (Python:
    `gzip.decompress(base64.b64decode(blob))`), then open the `.html` in a
    browser.

    Args:
        query: Search query text — draws only the chunks that match it. Omit (empty) to draw the whole memory with its
            clusters.
        top_k: Number of parent chunks to retrieve (default 10, at most 250);
            the matched children that made them rank are drawn. Ignored with
            no query.
        hulls: Draw a convex hull around each cluster (default off). Ignored
            with a query.

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true.
    """

    if top_k < 1:
        return tool_error("invalid_input", "top_k must be ≥ 1", retryable=False)

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("visualize_memory_embeddings", exc)
    _set_retrieval_thread(ctx, "visualize_memory_embeddings", user_id=user_id)
    lc = ctx.lifespan_context
    query = query.strip()
    if query:
        return await _visualize_query_embeddings(ctx, query, top_k, user_id=user_id)

    try:
        embedding_map = await load_embedding_map(lc["client"], lc["database"], user_id)
    except Exception as exc:  # noqa: BLE001
        return _retrieval_error("visualize_memory_embeddings", exc)
    if embedding_map is None:
        return NO_EMBEDDINGS_MESSAGE
    if not embedding_map.points:
        return unclustered_warning(embedding_map) or NO_EMBEDDINGS_MESSAGE

    payload = to_embedding_map_payload(embedding_map, hulls=hulls)
    summary = payload["summary"]
    warning = payload["warning"]
    if warning:
        summary = f"{warning}\n{summary}"

    return await _graph_tool_result(
        ctx,
        payload,
        summary,
        user_id=user_id,
        query="embedding-map",
    )


async def _visualize_query_embeddings(
    ctx: Context,
    query: str,
    top_k: int,
    *,
    user_id: PydanticObjectId,
) -> str | ToolResult:
    """Draw only the child chunks that match the query.

    Both modes have child chunks, so the ``rag`` search serves both. ``top_k`` is
    capped at the document limit of the map without a query.

    A match without 2D coordinates raises a warning. The warning comes first, so a
    model that relays only the opening line still reports the missing chunks.
    """

    lc = ctx.lifespan_context
    top_k = min(top_k, app_config.query.full_graph_max_docs)
    try:
        retrieval = await retrieve_parents(
            client=lc["client"],
            database=lc["database"],
            query=query,
            embedding_model=lc["embedding_model"],
            user_id=user_id,
            top_k=top_k,
        )
        hit_ids = {
            child.child_id
            for parent in retrieval.parents
            for child in parent.matched_children
        }
        if not hit_ids:
            return NO_RESULTS_MESSAGE.format(query=query)
        query_map = await load_query_map(
            lc["client"], lc["database"], user_id, hit_ids, with_reference=False
        )
    except Exception as exc:  # noqa: BLE001
        return _retrieval_error("visualize_memory_embeddings", exc)
    payload = to_query_map_payload(query_map, query)
    warning = payload["warning"]
    if not query_map.matched:
        return warning or NO_RESULTS_MESSAGE.format(query=query)
    summary = payload["summary"]
    if warning:
        summary = f"{warning}\n{summary}"
    return await _graph_tool_result(
        ctx,
        payload,
        summary,
        user_id=user_id,
        query=f"embedding-map {query}",
    )


async def _ingest(
    source: UrlSource | FileSource | ConversationSource,
    *,
    user_id: PydanticObjectId,
    dup_extra: dict[str, Any],
) -> str:
    """Submit an ingest and answer its **Ingest receipt** plus ``dup_extra``.

    There is no in-process fallback when Prefect is down. A ``ValueError`` for a
    bad URL or an oversized payload goes to the calling tool, which owns its error
    code.
    """

    try:
        receipt = await dispatch_online_pipeline(source, user_id)
    except PyMongoError as exc:
        return storage_error("ingest", exc)
    except ObjectNotFound:
        logger.exception("online-pipeline deployment is not registered")
        return tool_error(
            "configuration_error", DEPLOYMENT_MISSING_MESSAGE, retryable=False
        )
    except PrefectHTTPStatusError as exc:
        return _prefect_status_error(exc)
    except (httpx.ConnectError, httpx.TimeoutException) as exc:
        logger.exception(
            "Prefect API unreachable while dispatching the ingest: %s", exc
        )
        return tool_error(
            "pipeline_unavailable",
            "Prefect API unreachable — try again",
            retryable=True,
        )
    return json.dumps({**receipt.model_dump(), **dup_extra})


@mcp.tool
@track(tags=TAGS_INGESTION_MCP, name="ingest_url", create_duplicate_root_span=False)
async def ingest_url(url: str, ctx: Context) -> str:
    """Fetch a web page and ingest its content into memory.

    Answers an **Ingest receipt** — ``{"source_uri", "duplicate",
    "document_id", "flow_run_id", "status"}``. ``source_uri`` is the memory's
    natural key for the source. ``duplicate: true`` means it was ALREADY in
    memory at submit time: ``document_id`` names the existing Document,
    ``flow_run_id`` is null, ``status`` is ``"duplicate"`` and nothing was
    re-ingested — tell the user it is already known. ``duplicate: false`` means
    ONE ``online-pipeline`` flow run was submitted (``flow_run_id`` set,
    ``status`` its Prefect state, normally ``"scheduled"``): ingestion +
    extraction run out-of-band, so the source is NOT searchable yet when this
    returns. The answer also echoes the ``url`` you passed;
    ``source_uri`` may differ from it (a YouTube link canonicalises to
    ``https://www.youtube.com/watch?v=<id>``).

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true. A Prefect API that is down is
    ``pipeline_unavailable`` and worth retrying; an invalid
    ``PREFECT_API_KEY`` is ``configuration_error`` (not retryable); a
    non-http(s) link is ``unsupported_url`` and is not.

    Args:
        url: The web URL to fetch and ingest.
    """

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("ingest_url", exc)
    try:
        return await _ingest(
            UrlSource(uri=url), user_id=user_id, dup_extra={"url": url}
        )
    except ValueError as exc:
        return tool_error("unsupported_url", str(exc), retryable=False)
    except Exception as exc:  # noqa: BLE001
        return internal_error("ingest_url", exc)


@mcp.tool
@track(tags=TAGS_INGESTION_MCP, name="ingest_file", create_duplicate_root_span=False)
async def ingest_file(
    file_path: str,
    content: str,
    ctx: Context,
    title: str | None = None,
) -> str:
    """Ingest a file's text content into memory.

    The server never opens ``file_path`` — it may not share a filesystem with
    you. Read the file YOURSELF and pass its text as ``content``.

    Answers an **Ingest receipt** — ``{"source_uri", "duplicate",
    "document_id", "flow_run_id", "status"}``. ``source_uri`` is the memory's
    natural key for the source. ``duplicate: true`` means it was ALREADY in
    memory at submit time: ``document_id`` names the existing Document,
    ``flow_run_id`` is null, ``status`` is ``"duplicate"`` and nothing was
    re-ingested — tell the user it is already known. ``duplicate: false`` means
    ONE ``online-pipeline`` flow run was submitted (``flow_run_id`` set,
    ``status`` its Prefect state, normally ``"scheduled"``): ingestion +
    extraction run out-of-band, so the source is NOT searchable yet when this
    returns. The answer also echoes the ``file_path`` you passed
    (``source_uri`` is ``file://<path>``).

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true.

    Args:
        file_path: Absolute path of the file on YOUR machine. Identity only:
            it becomes the dedup key (source_uri) and default title, so always
            pass the same absolute form for the same file.
        content: The file's text, read by you (convert non-text formats to
            plain text/markdown first).
        title: Optional title override. Defaults to the filename.
    """

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("ingest_file", exc)
    try:
        return await _ingest(
            FileSource(path=file_path, content=content, title=title),
            user_id=user_id,
            dup_extra={"file_path": file_path},
        )
    except ValueError as exc:
        return tool_error("file_error", str(exc), retryable=False)
    except Exception as exc:  # noqa: BLE001
        return internal_error("ingest_file", exc)


@mcp.tool
@track(tags=TAGS_INGESTION_MCP, name="search_web", create_duplicate_root_span=False)
async def search_web(
    query: str,
    ctx: Context,
    num_results: int = 10,
    country: str | None = None,
    language: str | None = None,
    ingest: bool = False,
    ingest_top_k: int | None = None,
    ingest_urls: list[str] | None = None,
) -> str:
    """Run an on-demand web search.

    Bing organic results via Bright Data's SERP API — Google is not offered:
    its organic links are opaque `/goto` tokens the SERP zone cannot resolve
    (2026-10).

    Returns SERP results (rank, title, URL, snippet) directly to the caller.
    By default, does NOT ingest anything into memory — call
    `ingest_url` afterwards on URLs you want to keep, or call `search_web`
    with `ingest=true` for ingestion.

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true. (The nested ``ingest`` block of a SUCCESSFUL answer
    is a sub-result, not an envelope: it reports ``triggered`` plus, on a
    failed trigger, its own ``error`` text.)

    Args:
        query: The search query.
        num_results: Maximum number of organic results to return (default 10).
        country: Optional 2-letter ISO country code for geo-targeting (e.g. "us").
        language: Optional language, mapped to Bing's `setLang` (e.g. "en" or
            "en-US").
        ingest: If true, submit ONE `offline-pipeline` run that stores the
            selected pages. They are NOT searchable until the memory pipeline
            processes them. Default false.
        ingest_top_k: When `ingest=true`, ingest only the first K URLs from
            the SERP results. Ignored if `ingest_urls` is provided.
        ingest_urls: When `ingest=true`, ingest exactly these URLs (overrides
            `ingest_top_k` and the SERP results).
    """

    if not ingest and (ingest_top_k is not None or ingest_urls is not None):
        return tool_error(
            "invalid_input",
            "ingest_urls/ingest_top_k passed but ingest=false",
            retryable=False,
        )

    if ingest and ingest_urls is not None and len(ingest_urls) == 0:
        return tool_error("invalid_input", "ingest_urls is empty", retryable=False)

    if ingest_top_k is not None and ingest_top_k < 1:
        return tool_error(
            "invalid_input",
            f"ingest_top_k must be >= 1 (got {ingest_top_k}); omit it to "
            "ingest all SERP results",
            retryable=False,
        )

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("search_web", exc)

    try:
        results = await web_search(
            query,
            num_results=num_results,
            country=country,
            language=language,
        )
    except ValueError as exc:
        return tool_error("invalid_input", str(exc), retryable=False)
    except BrightDataConfigurationError as exc:
        return tool_error("configuration_error", str(exc), retryable=False)
    except BrightDataCooldownError as exc:
        return tool_error(
            "fetch_failed",
            "Bright Data SERP is cooling down this query — retry in 15 s or "
            f"more: {exc}",
            retryable=True,
        )
    except BrightDataRequestError as exc:
        return tool_error("fetch_failed", str(exc), retryable=True)
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        return tool_error(
            "http_error",
            f"HTTP {status_code} from Bright Data SERP API",
            retryable=_http_retryable(status_code),
        )
    except (httpx.ConnectError, httpx.TimeoutException) as exc:
        return tool_error(
            "network_error",
            f"Could not reach Bright Data SERP API: {str(exc) or type(exc).__name__}",
            retryable=True,
        )
    except Exception as exc:  # noqa: BLE001
        return internal_error("search_web", exc)

    payload: dict[str, Any] = {
        "query": query,
        "results": [r.model_dump() for r in results],
    }

    if ingest:
        payload["ingest"] = await _build_ingest_block(
            results, ingest_top_k, ingest_urls, user_id=user_id
        )

    return json.dumps(payload, indent=2)


async def _build_ingest_block(
    results: list[Any],
    ingest_top_k: int | None,
    ingest_urls: list[str] | None,
    *,
    user_id: PydanticObjectId,
) -> dict[str, Any]:
    """Submit the batch ingest and describe it in the search answer.

    A failed submit is reported in the block, because the search itself succeeded.
    """

    if ingest_urls is not None:
        selected: list[str] = list(ingest_urls)
    elif ingest_top_k is not None:
        selected = [r.url for r in results[:ingest_top_k]]
    else:
        selected = [r.url for r in results]

    if not selected:
        return {
            "triggered": False,
            "urls": [],
            "detail": "no urls to ingest",
        }

    try:
        trigger = await _trigger_url_batch_ingest(selected, user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to submit the web ingest run: %r", exc)
        return {
            "triggered": False,
            "urls": selected,
            "error": str(exc) or type(exc).__name__,
        }

    return {
        "triggered": True,
        "urls": selected,
        "flow_run_id": trigger["flow_run_id"],
        "tracking_url": trigger["tracking_url"],
    }


@mcp.tool
@track(tags=TAGS_MCP, name="scrape_web", create_duplicate_root_span=False)
async def scrape_web(
    urls: list[str],
    ctx: Context,
    data_format: Literal["markdown", "html"] = "markdown",
    max_chars: int | None = _SCRAPE_DEFAULT_MAX_CHARS,
    timeout_seconds: float = 60.0,
) -> str:
    """Fetch the rendered content of one or more URLs without ingesting.

    Returns markdown (or HTML) for each URL directly to the caller. Does NOT
    write to MongoDB and does NOT trigger memory extraction. Pair with
    ``search_web`` to read SERP results inline; call ``ingest_url``
    afterwards on whichever URLs are worth keeping.

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true. Per-URL failures are NOT errors: they come back
    inside ``results`` with ``success: false``.

    Args:
        urls: List of absolute http:// or https:// URLs. Max 5 per call.
        data_format: ``"markdown"`` (default, best for LLM input) or
            ``"html"``.
        max_chars: Per-URL truncation cap. Default 30000 (~7-8K tokens).
            Pass ``None`` to disable truncation.
        timeout_seconds: Per-URL HTTP timeout passed to httpx.
    """

    if not urls:
        return tool_error("invalid_input", "urls is empty", retryable=False)

    if len(urls) > _SCRAPE_MAX_URLS_PER_CALL:
        return tool_error(
            "invalid_input",
            f"max {_SCRAPE_MAX_URLS_PER_CALL} urls per call (got {len(urls)})",
            retryable=False,
        )

    if max_chars is not None and max_chars < 1:
        return tool_error(
            "invalid_input", "max_chars must be >= 1 or None", retryable=False
        )

    try:
        await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("scrape_web", exc)

    try:
        results = await asyncio.gather(
            *[
                _scrape_one(
                    u,
                    data_format=data_format,
                    max_chars=max_chars,
                    timeout_seconds=timeout_seconds,
                )
                for u in urls
            ]
        )
    except Exception as exc:  # noqa: BLE001
        return internal_error("scrape_web", exc)

    succeeded = sum(1 for r in results if r["success"])

    payload: dict[str, Any] = {
        "requested": len(urls),
        "succeeded": succeeded,
        "failed": len(urls) - succeeded,
        "results": results,
    }

    return json.dumps(payload, indent=2)


@mcp.tool
@track(
    tags=TAGS_INGESTION_MCP,
    name="ingest_conversation",
    create_duplicate_root_span=False,
)
async def ingest_conversation(
    conversation_text: str,
    ctx: Context,
    title: str | None = None,
    session_uri: str | None = None,
    session_started_at: str | None = None,
) -> str:
    """Extract knowledge from a conversation and add it to memory.

    Answers an **Ingest receipt** — ``{"source_uri", "duplicate",
    "document_id", "flow_run_id", "status"}``. ``source_uri`` is the memory's
    natural key for the source. ``duplicate: true`` means it was ALREADY in
    memory at submit time: ``document_id`` names the existing Document,
    ``flow_run_id`` is null, ``status`` is ``"duplicate"`` and nothing was
    re-ingested — tell the user it is already known. ``duplicate: false`` means
    ONE ``online-pipeline`` flow run was submitted (``flow_run_id`` set,
    ``status`` its Prefect state, normally ``"scheduled"``): ingestion +
    extraction run out-of-band, so the source is NOT searchable yet when this
    returns. The chunk rows (and, in ``graphrag``, the people /
    tasks / preferences and their relationships) are written out-of-band by a
    worker.

    Errors answer ``{error_type, retryable, message}`` — retry only when
    ``retryable`` is true.

    Args:
        conversation_text: The full conversation text to process.
        title: Optional title for the conversation document.
        session_uri: Optional caller-supplied stable session identifier
            (e.g. ``"claude-session://abc"``, ``"openai-thread://..."``).
            When provided, becomes the Document's ``source_uri``
            verbatim — so two callers passing the same ``session_uri``
            dedupe to a single Document even if the text changes between
            calls. When omitted, falls back to a content-hash
            ``conversation://`` URI (Phase-1 behavior).
        session_started_at: Optional ISO-8601 UTC timestamp marking when
            the session began (e.g. ``"2026-05-17T14:30:00Z"``). Stored
            on ``Document.metadata["session_started_at"]``. Must be
            timezone-aware; naive timestamps are rejected.
    """

    if not conversation_text.strip():
        return tool_error(
            "invalid_input", "Conversation text must not be empty.", retryable=False
        )

    parsed_session_started_at = None
    if session_started_at is not None:
        from datetime import datetime as _dt

        try:
            parsed_session_started_at = _dt.fromisoformat(
                session_started_at.replace("Z", "+00:00")
            )
        except ValueError as exc:
            return tool_error(
                "invalid_input",
                "session_started_at must be an ISO-8601 datetime string "
                f"(e.g. '2026-05-17T14:30:00Z'); got {session_started_at!r}: {exc}",
                retryable=False,
            )

    try:
        user_id = await request_user.resolve_request_user(ctx)
    except REQUEST_USER_ERRORS as exc:
        return request_user_error("ingest_conversation", exc)
    try:
        return await _ingest(
            ConversationSource(
                text=conversation_text,
                title=title,
                session_uri=session_uri,
                session_started_at=parsed_session_started_at,
            ),
            user_id=user_id,
            dup_extra={},
        )
    except ValueError as exc:
        return tool_error("invalid_input", str(exc), retryable=False)
    except Exception as exc:  # noqa: BLE001
        return internal_error("ingest_conversation", exc)
