# Deploying the MCP server

A quick note on what it takes to deploy the Tree FastMCP server to FastMCP Gateway (formerly Prefect Horizon), from Chapter 5, section `5.4.4` of the book. It assumes the cloud stack from [Deploying MongoDB](../ch03/02_deploying_mongodb.md) and [Deploying Prefect](../ch03/03_deploying_prefect.md) is already up: the Atlas cluster, a signed-up user, and the Prefect Cloud pipelines with at least one indexing run.

## Order of operations

Each step depends on the previous one at boot time, except the sign-up: the server resolves the user per request, so a missing sign-up shows up at the first request, not at boot.

1. **MongoDB Atlas** (`make memory-atlas-up`). FastMCP Gateway has static egress IPs only on its paid plans and M0 supports no private endpoints, so add `0.0.0.0/0` to `ATLAS_ACCESS_CIDRS` and re-run `atlas-up`, or the server can't reach the cluster. The database is then protected by SCRAM auth and TLS only.

TODO: Add example of how ATLAS_ACCESS_CIDRS looks like + where to put it

2. **User sign-up** (`make memory-signup USER_IDENTIFIER=<email> NAME="<name>"`). The identifier must be the user's FastMCP Gateway account email; a missing sign-up surfaces at the first request as `configuration_error`.
3. **Prefect Cloud pipelines** (`make memory-deploy-prefect-setup-up`, then one indexing run). The indexing run creates the Atlas Search indexes. The MCP server only queries them, so search returns nothing until this run has happened.
4. **FastMCP Gateway.** Sign in at [horizon.prefect.io](https://horizon.prefect.io) (the old name stays in its addresses) with GitHub, give its GitHub App access to your fork, and select it. Pick a server name, which becomes your address: `https://<your-server-name>.fastmcp.app/mcp`. Set the entrypoint to `apps/memory/src/tree/mcp/server.py:mcp`, add the environment variables below, and deploy. From then on, every push to your fork's `main` redeploys, and every PR gets a preview deployment.
5. **Clients.** Point them to your server, as explained in [Auth and clients](#auth-and-clients).

TODO: Instead of this vague point 5 create a new section where we explain how to setup the MCP server with HTTP, connecting to the deployed server (while in file 4 we explain only the stdio local setup)

## Environment variables

FastMCP Gateway reads its environment from its own dashboard (Settings → Environment), not from `.env.prod`. Add the values to the Production tab only: . On top of the credentials from `.env.prod`, it needs two FastMCP Gateway-specific values:

| Variable | Why |
| --- | --- |
| `MCP_SKIP_INDEX_BOOTSTRAP=true` | Creating indexes and waiting for mongot to sync takes minutes, which blows FastMCP Gateway's 60s readiness window. |
| `TREE_WORKING_DIR=/tmp/.tree` | The install dir is read-only. Deep-search session files go here (graph downloads live in Mongo). |

Do not set `TREE_USER_IDENTIFIER` on FastMCP Gateway: it is ignored there. Optional: `TREE_MCP__GRAPH_FILE_TTL_SECONDS` sets how long a download link stays readable (default 300).

The **Add variable** dialog accepts a pasted `.env` file (⌘V / Ctrl+V), which adds every key at once. So the sync routine is:

1. Copy `.env.prod` without its `TREE_USER_IDENTIFIER` line, plus the two rows above.
2. Paste it into **Add variable**, scoped to **Production**.
3. **Redeploy.** New values apply only on the next deployment, so a rotated key does nothing until you push or redeploy.

Good example: rotate `PREFECT_API_KEY` in Prefect Cloud, paste the new value, redeploy, then re-run the smoke test below. 

Bad example: rotate the key in `.env.prod` only. FastMCP Gateway keeps the stale key, every ingest fails with a Prefect `401 Unauthorized`, and the tool answers `configuration_error` naming `PREFECT_API_KEY`.

> [!WARNING]
> Each PR creates a preview environment. These are expected to fail. To keep it simple only main production works.

## Auth and clients

Auth is platform-level: FastMCP Gateway OAuth plus org membership, so the endpoint answers 401 without a bearer token. Claude Code and Pi are already configured to connect to your server. Add its address to both `.env` and `.env.prod`, then start your client from a terminal in this repository. direnv loads the file of the active environment (`make env-status`), so having it in both keeps the connection working when you switch:

```bash
TREE_MEMORY_CLOUD_URL=https://<your-server-name>.fastmcp.app/mcp
```

- **Claude Code** ([`.mcp.json`](../../.mcp.json)): sign in with `/mcp`.
- **Pi** ([`.pi/mcp.json`](../../.pi/mcp.json)): trust the project when asked. Your browser opens to sign in on the first connection.

To use the desktop app instead of the CLI, see [Optional: Claude desktop app](#optional-claude-desktop-app).

Python clients use `tree.mcp.client.get_cloud_client` (`auth="oauth"`). A personal API key (`Authorization: Bearer fmcp_…`) resolves to the same actor email as the OAuth session.

**Keep FastMCP Gateway Authentication enabled (Access mode never "Disabled").** With it disabled, any caller can impersonate any user. 

Giving someone access means two steps: invite them to the FastMCP Gateway org, then run `make memory-signup USER_IDENTIFIER=<their FastMCP Gateway account email>`. 

A service-account key carries no email, so its calls answer `configuration_error`.

## Optional: Claude desktop app

The desktop app doesn't load direnv, so it can't read `TREE_MEMORY_CLOUD_URL`. Give it your server's address directly:

TODO: Clarify why the code tab command overrides their project based tree memory entry

- **Code tab:** run the command below once, from this repository. It overrides the `tree-memory` entry from `.mcp.json` on your machine only. Then, start a new session and sign in with `/mcp`.

    ```bash
    claude mcp add --scope local --transport http tree-memory https://<your-server-name>.fastmcp.app/mcp
    ```

- **Chats:** open **Customize** → **Connectors** → **Add** → **Add custom connector**, and paste `https://<your-server-name>.fastmcp.app/mcp`. This makes your memory available in any conversation, outside this repository.

The local server, `tree-memory-local`, works in the Code tab without any of this.

## Remote usage notes

TODO: Instead of these vague notes, better provide prompts to paste into claude/pi to trigger the core scenarios: ingest a local file, ingest an article, search something inside the memory, visualize the embedding map, visualize the data structure

- **`ingest_file`** returns once the Prefect run is submitted, so the file is searchable only after that run finishes.
- **`as_html_file=true`** returns a `graphs://<name>.html.gz` link that expires after ~5 minutes. Save its `blob` to `blob.b64`, then run `base64 -d < blob.b64 | gunzip > map.html` and open the file (it needs internet to render).

## Smoke test after each deploy

Call every tool against the `tree-memory` server, then check FastMCP Gateway's two log views:

TODO: Reframe this as "Checking if the deployment works well on FastMCP Gateway"
TODO: Add screenshot for the traffic logs and deployments

- **Traffic Logs** list each MCP request with its status and duration. Click a red row to see the JSON-RPC error.
- **Deployments → View server logs** shows the Python tracebacks behind those errors.

## Teardown

TODO: Add these teardown commands within all the other deployment tutorials (data pipeline, memory pipeline, mongodb atlas)

In reverse order: delete the FastMCP Gateway server (UI), then `make memory-deploy-prefect-setup-down`, then `make memory-atlas-down`.
