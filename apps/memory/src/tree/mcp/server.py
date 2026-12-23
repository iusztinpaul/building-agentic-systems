"""FastMCP server that exposes the memory in one **Memory mode**.

``MEMORY_MODE`` is read once at import, so a change needs a restart. The graph
tools are imported only in ``graphrag`` mode. Each mode has its own
instructions, because the model must not be told about a tool that the server
does not register.

Prefect Horizon loads this file by path under the module name ``server``. The
tool modules import ``tree.mcp.server``, which would run the file a second time
and register the tools on another ``FastMCP`` instance. The ``sys.modules``
alias prevents that.
"""

import logging
import sys
import uuid
from collections.abc import AsyncGenerator
from typing import Any, Literal

from fastmcp import FastMCP
from fastmcp.server.lifespan import lifespan

from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.mcp.log_filters import install_unknown_request_method_filter
from tree.memory.rag.indexing import (
    assert_settings_match_live_vector_index,
    ensure_indexes,
)
from tree.models.get_model import get_embedding_model, get_llm
from tree.observability import configure_opik, flush_opik

logger = logging.getLogger(__name__)

install_unknown_request_method_filter()


MEMORY_MODE: Literal["rag", "graphrag"] = app_config.memory.mode


@lifespan
async def app_lifespan(server: FastMCP) -> AsyncGenerator[dict[str, Any], None]:
    """Connect to MongoDB and build the models at startup.

    The models are not warmed here. A Modal container stops after about 5 idle
    minutes, so the **Warm gate** warms a model at its first use.

    The index assertion fails the boot when the configured embedding dimension
    differs from the live index. ``MCP_SKIP_INDEX_BOOTSTRAP`` skips the index work
    on a serverless host. That work can take minutes, and Horizon waits only 60
    seconds for the server to be ready.

    ``thread_id`` groups the traces of one server process, because FastMCP has no
    session id that is stable across tool calls.
    """

    configure_opik()

    database = settings.mongo.mongo_initdb_database
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        database,
    )
    llm = get_llm()
    embedding_model = get_embedding_model()

    thread_id = f"mcp-session-{uuid.uuid4()}"

    if settings.mcp_skip_index_bootstrap:
        logger.info(
            "MCP_SKIP_INDEX_BOOTSTRAP set — skipping ensure_indexes + "
            "vector-index assertion (fast serverless boot)."
        )
    else:
        await ensure_indexes(client, database, embedding_model=embedding_model)
        await assert_settings_match_live_vector_index(client, database)

    logger.info("MCP server ready (database=%s, thread_id=%s)", database, thread_id)
    try:
        yield {
            "client": client,
            "database": database,
            "llm": llm,
            "embedding_model": embedding_model,
            "thread_id": thread_id,
        }
    finally:
        await client.close()
        flush_opik()
        logger.info("MCP server shut down")


_GRAPHRAG_INSTRUCTIONS = (
    "Query and build a personal knowledge graph of documents, people, tasks, "
    "and preferences. Use 'query_memory' for flexible natural language "
    "queries. Use 'search_memory' as a reliable fallback for semantic similarity search. "
    "Use 'deep_search_memory' for broad exploration — it saves results to disk and "
    "returns a lightweight index; read individual files for details. "
    "Use 'search_web' for on-demand web searches that don't write to memory. "
    "Use 'ingest_url' to add web content, 'ingest_file' for local files, "
    "and 'ingest_conversation' to extract knowledge from conversations. "
    "Use 'visualize_memory_structure' to show the knowledge graph (documents, "
    "chunks, entities and their relations) as an interactive view, optionally "
    "narrowed to a query. "
    "Use 'visualize_memory_embeddings' to show a 2D map of the memory's topics "
    "(clusters of chunk embeddings) when the user asks what the memory holds, "
    "or, with a query, only the matching chunks (no clusters)."
)

_RAG_INSTRUCTIONS = (
    "Search and grow a personal memory of documents, files, and conversations. "
    "Use 'search_memory' to retrieve the passages that answer a question — it "
    "returns whole parent chunks with their document metadata, best match first. "
    "Use 'search_web' for on-demand web searches and 'scrape_web' to read specific "
    "pages inline; neither writes to memory. "
    "Use 'ingest_url' to add web content, 'ingest_file' for local files, "
    "and 'ingest_conversation' to store what a conversation established. "
    "Use 'visualize_memory_structure' to show how the memory is organised — "
    "documents and the chunks they split into — optionally narrowed to a query. "
    "Use 'visualize_memory_embeddings' to show a 2D map of the memory's topics "
    "(clusters of chunk embeddings) when the user asks what the memory holds, "
    "or, with a query, only the matching chunks (no clusters)."
)

mcp = FastMCP(
    "Tree Memory",
    instructions=(
        _GRAPHRAG_INSTRUCTIONS if MEMORY_MODE == "graphrag" else _RAG_INSTRUCTIONS
    ),
    lifespan=app_lifespan,
)

sys.modules.setdefault("tree.mcp.server", sys.modules[__name__])

import tree.mcp.tools  # noqa: E402, F401

if MEMORY_MODE == "graphrag":
    import tree.mcp.graph_tools  # noqa: E402, F401
