# Running the MCP Server

The guide for Chapter 5 on running the Tree MCP server locally. It assumes the local stack from [Local Setup](../../setup/README.md) is up and that you ran the memory pipeline from [Setting Up the Memory Pipeline](01_setup_memory_pipeline.md).

## 1. Serve It

The MCP server exposes the memory as tools. Over stdio, the default, a client spawns it as a subprocess. Over HTTP, it listens on port 8000:

```bash
make memory-serve-mcp                             # stdio
make memory-serve-mcp TRANSPORT=streamable-http   # HTTP
```

You rarely start it by hand: the repo-root [`.mcp.json`](../../.mcp.json) already declares it, so Claude Code and the harness spawn it on their own. To connect the Claude desktop app to the deployed server, see [Optional: Claude Desktop App](05_deploying_mcp_server.md#optional-claude-desktop-app).

## 2. Who the Server Acts For

The server resolves the user on every request:

- **Over stdio** it reads `TREE_USER_IDENTIFIER` from `.env`. Set it to the email you signed up with in [Local Setup](../../setup/README.md#first-checks).
- **Over HTTP** it reads the `horizon-actor-email` header, which Prefect Horizon sets in production. A request without it answers `configuration_error`.

## 3. Search and Scrape the Web From the CLI

The two web tools also have CLIs. Neither writes to the memory unless you ask for it:

```bash
make memory-search-web QUERY="MongoDB Atlas vector search" NUM_RESULTS=5
make memory-search-web QUERY="MongoDB Atlas vector search" INGEST=true INGEST_TOP_K=2
make memory-scrape-web URLS="https://example.com,https://www.iana.org/help/example-domains"
```

They need `BRIGHTDATA_API_KEY`, plus `BRIGHTDATA_SERP_ZONE` for search and `BRIGHTDATA_UNLOCKER_ZONE` for scraping. [Offline Batch Processing](../ch03/01_offline_pipeline.md#running-the-backfill) shows how to create both zones.

## 4. Store Your Claude Code Sessions

The repo-root `.claude/settings.json` wires Claude Code's `SessionEnd` hook to [`apps/memory/scripts/hook_session_end.py`](../../apps/memory/scripts/hook_session_end.py). When a session ends, it stores the session's text in the memory through the local MCP server.

- It skips transcripts under 200 words and never fails your session: it always exits 0.
- To turn it off, set `"disableAllHooks": true` in `.claude/settings.local.json`.

## Next Steps

To serve the same MCP server from the cloud, continue with [Deploying the MCP Server](05_deploying_mcp_server.md).
