# Deploying the MCP Server

A quick note on what it takes to deploy the Tree FastMCP server to Prefect Horizon, from Chapter 5, section `5.4.4` of the book. It assumes the cloud stack from [Deploying MongoDB](../ch03/02_deploying_mongodb.md) and [Deploying Prefect](../ch03/03_deploying_prefect.md) is already up: the Atlas cluster, a signed-up user, and the Prefect Cloud pipelines with at least one indexing run.

## Order of Operations

Each step depends on the previous one at boot time, except the sign-up: the server resolves the user per request, so a missing sign-up shows up at the first request, not at boot.

1. **MongoDB Atlas** (`make memory-atlas-up`). Horizon publishes no static egress IPs and M0 supports no private endpoints, so add `0.0.0.0/0` to `ATLAS_ACCESS_CIDRS` and re-run `atlas-up`, or the server can't reach the cluster. The database is then protected by SCRAM auth and TLS only.
2. **User sign-up** (`make memory-signup USER_IDENTIFIER=<email> NAME="<name>"`). The identifier must be the user's Horizon account email; a missing sign-up surfaces at the first request as `configuration_error`.
3. **Prefect Cloud pipelines** (`make memory-deploy-prefect-setup-up`, then one indexing run). The indexing run creates the Atlas Search indexes. The MCP server only queries them, so search returns nothing until this run has happened.
4. **Horizon.** Connect the GitHub repo and set the entrypoint to `apps/memory/src/tree/mcp/server.py:mcp`. Every push to `main` redeploys, and every PR gets a preview deployment.

## Environment Variables

Horizon reads its environment from its own dashboard (Settings → Environment), not from `.env.prod`. On top of the credentials from `.env.example`, it needs two Horizon-specific values:

| Variable | Why |
| --- | --- |
| `MCP_SKIP_INDEX_BOOTSTRAP=true` | Creating indexes and waiting for mongot to sync takes minutes, which blows Horizon's 60s readiness window. |
| `TREE_WORKING_DIR=/tmp/.tree` | The install dir is read-only. Deep-search session files go here (graph downloads live in Mongo). |

Do not set `TREE_USER_IDENTIFIER` on Horizon: it is ignored there. Optional: `TREE_MCP__GRAPH_FILE_TTL_SECONDS` sets how long a download link stays readable (default 300).

The **Add variable** dialog accepts a pasted `.env` file (⌘V / Ctrl+V), which adds every key at once. So the sync routine is:

1. Copy `.env.prod` without its `TREE_USER_IDENTIFIER` line, plus the two rows above.
2. Paste it into **Add variable**, scoped to **Production**.
3. **Redeploy.** New values apply only on the next deployment, so a rotated key does nothing until you push or redeploy.

Good example: rotate `PREFECT_API_KEY` in Prefect Cloud, paste the new value, redeploy, then re-run the smoke test below. Bad example: rotate the key in `.env.prod` only. Horizon keeps the stale key, every ingest fails with a Prefect `401 Unauthorized`, and the tool answers `configuration_error` naming `PREFECT_API_KEY`.

## Auth and Clients

Auth is platform-level: Horizon OAuth plus org membership, so the endpoint answers 401 without a bearer token. Claude Code connects through `.mcp.json` (`"type": "http", "url": "https://tree-memory.fastmcp.app/mcp"`) and signs in with `/mcp`. Python clients use `tree.mcp.client.get_cloud_client` (`auth="oauth"`). A personal API key (`Authorization: Bearer fmcp_…`) resolves to the same actor email as the OAuth session.

**Keep Horizon Authentication enabled (Access mode never "Disabled").** With it disabled, any caller can impersonate any user. Giving someone access means two steps: invite them to the Horizon org, then run `make memory-signup USER_IDENTIFIER=<their Horizon account email>`. A service-account key carries no email, so its calls answer `configuration_error`.

## Remote Usage Notes

- **`ingest_file`** returns once the Prefect run is submitted, so the file is searchable only after that run finishes.
- **`as_html_file=true`** returns a `graphs://<name>.html.gz` link that expires after ~5 minutes. Save its `blob` to `blob.b64`, then run `base64 -d < blob.b64 | gunzip > map.html` and open the file (it needs internet to render).

## Smoke Test After Each Deploy

Call every tool against the `tree-memory` server, then check Horizon's two log views:

- **Traffic Logs** list each MCP request with its status and duration. Click a red row to see the JSON-RPC error.
- **Deployments → View server logs** shows the Python tracebacks behind those errors.

Minimum pass: `search_memory` returns `outcome: "found"`, and `ingest_file` returns a `flow_run_id` whose run lands in Atlas. After that, search for a marker phrase you put in the ingested file.

## Teardown

In reverse order: delete the Horizon server (UI), then `make memory-deploy-prefect-setup-down`, then `make memory-atlas-down`.
