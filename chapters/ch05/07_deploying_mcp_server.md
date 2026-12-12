# Deploying the MCP server

A quick note on what it takes to deploy the Tree FastMCP server to FastMCP Gateway (formerly Prefect Horizon), from Chapter 5, section `5.4.4` of the book. It assumes the cloud stack from [Deploying MongoDB](../ch03/02_deploying_mongodb.md) and [Deploying Prefect](../ch03/03_deploying_prefect.md) is already up: the Atlas cluster, a signed-up user, and the Prefect Cloud pipelines with at least one indexing run.

## Order of operations

Each step depends on the previous one at boot time, except the sign-up: the server resolves the user per request, so a missing sign-up shows up at the first request, not at boot.

1. **MongoDB Atlas** (`make memory-atlas-up`). FastMCP Gateway has static egress IPs only on its paid plans and M0 supports no private endpoints, so the cluster must accept connections from any IP. Add `0.0.0.0/0` to `ATLAS_ACCESS_CIDRS` in `.env.prod`, next to your own IP, and re-run `make memory-atlas-up`:

    ```bash
    ATLAS_ACCESS_CIDRS=203.0.113.4/32,0.0.0.0/0
    ```

    The database is then protected only by its username and password, and TLS.
2. **User sign-up** (`make memory-signup USER_IDENTIFIER=<email> NAME="<name>"`). The identifier must be the user's FastMCP Gateway account email; a missing sign-up surfaces at the first request as `configuration_error`.
3. **Prefect Cloud pipelines** (`make memory-deploy-prefect-setup-up`, then one indexing run). The indexing run creates the Atlas Search indexes. The MCP server only queries them, so search returns nothing until this run has happened.
4. **FastMCP Gateway.** Sign in at [horizon.prefect.io](https://horizon.prefect.io) (the old name stays in its addresses) with GitHub, give its GitHub App access to your fork, and select it. Pick a server name, which becomes your address: `https://<your-server-name>.fastmcp.app/mcp`. Set the entrypoint to `apps/memory/src/tree/mcp/server.py:mcp`, add the environment variables below, and deploy. From then on, every push to your fork's `main` redeploys, and every PR gets a preview deployment.
5. **Clients.** Point them to your server, as explained in [Connecting your clients](#connecting-your-clients).

## Environment variables

FastMCP Gateway reads its environment from its own dashboard (Settings → Environment), not from `.env.prod`. Add the values to the **Production** tab only. On top of the credentials from `.env.prod`, it needs two FastMCP Gateway-specific values:

| Variable | Why |
| --- | --- |
| `MCP_SKIP_INDEX_BOOTSTRAP=true` | Creating indexes and waiting for mongot to sync takes minutes, which blows FastMCP Gateway's 60s readiness window. |
| `TREE_WORKING_DIR=/tmp/.tree` | The install dir is read-only. Deep-search session files go here (graph downloads live in Mongo). |

Do not set `TREE_USER_IDENTIFIER` on FastMCP Gateway: it is ignored there. Optional: `TREE_MCP__GRAPH_FILE_TTL_SECONDS` sets how long a download link stays readable (default 300).

The **Add variable** dialog accepts a pasted `.env` file (⌘V / Ctrl+V), which adds every key at once. So the sync routine is:

1. Copy `.env.prod` without its `TREE_USER_IDENTIFIER` line, plus the two rows above.
2. Paste it into **Add variable**, scoped to **Production**.
3. **Redeploy.** New values apply only on the next deployment, so a rotated key does nothing until you push or redeploy.

Good example: rotate `PREFECT_API_KEY` in Prefect Cloud, paste the new value, redeploy, then [check the deployment](#checking-the-deployment-on-fastmcp-gateway) again.

Bad example: rotate the key in `.env.prod` only. FastMCP Gateway keeps the stale key, every ingest fails with a Prefect `401 Unauthorized`, and the tool answers `configuration_error` naming `PREFECT_API_KEY`.

> [!WARNING]
> Each PR creates a preview environment. These are expected to fail. To keep it simple only main production works.

## Connecting your clients

The local server runs over stdio, as a subprocess of your client. The deployed one runs over HTTP, so your client needs only its address. Add it to both `.env` and `.env.prod`:

```bash
TREE_MEMORY_CLOUD_URL=https://<your-server-name>.fastmcp.app/mcp
```

Then, start your client from a terminal in this repository. direnv loads the file of the active environment (`make env-status`), so having the address in both keeps the connection working when you switch.

### Claude Code

Start `claude`, run `/mcp`, select `tree-memory`, and sign in with your FastMCP Gateway account. It's declared in [`.mcp.json`](../../.mcp.json).

### Pi

Start `pi` and trust the project when asked. Your browser opens to sign in on the first connection. It's declared in [`.pi/mcp.json`](../../.pi/mcp.json).

### Optional: Claude desktop app

- **Code tab:** run the command below once, from this repository. Then, start a new session and sign in with `/mcp`.

    ```bash
    claude mcp add --scope local --transport http tree-memory https://<your-server-name>.fastmcp.app/mcp
    ```

    You need it because the desktop app doesn't load direnv, so the `tree-memory` entry from `.mcp.json` can't find your address. When two servers have the same name, Claude Code uses the `local` one over the project one. Thus, this command replaces that entry, only on your machine and only for this repository.

- **Chats:** open **Customize** → **Connectors** → **Add** → **Add custom connector**, and paste `https://<your-server-name>.fastmcp.app/mcp`. This makes your memory available in any conversation, outside this repository.

The local server, `tree-memory-local`, works in the Code tab without any of this.

### Authentication

FastMCP Gateway signs users in and tells the server their email on every request, through the `horizon-actor-email` header. The server uses it to find the user. Requests without a sign-in answer 401.

**Keep FastMCP Gateway Authentication enabled (Access mode never "Disabled").** With it disabled, any caller can impersonate any user.

To give someone access, invite them to your FastMCP Gateway organization, then sign them up with the same email: `make memory-signup USER_IDENTIFIER=<their FastMCP Gateway account email>`.

Python clients use `tree.mcp.client.get_cloud_client`, or a personal API key (`Authorization: Bearer fmcp_…`). A service-account key carries no email, so its calls answer `configuration_error`.

## Using the deployed memory

Paste these prompts into Claude Code, one at a time. In Pi, replace `/tree-memory` with `/skill:tree-memory`.

Ingest a local file:

```text
/tree-memory Using the cloud tree-memory server, ingest the file data/notes/owning-your-context-layer.md
```

Ingest an article:

```text
/tree-memory Using the cloud tree-memory server, ingest https://www.anthropic.com/engineering/contextual-retrieval
```

Search the memory:

```text
/tree-memory Using the cloud tree-memory server, what do I know about context layers?
```

See how the memory is structured:

```text
/tree-memory Using the cloud tree-memory server, show me the structure of my memory for "context engineering"
```

See the embedding map:

```text
/tree-memory Using the cloud tree-memory server, show me the embedding map of my memory
```

Ingestion runs on Prefect Cloud, so a new file or article becomes searchable only after its run finishes. The two visualizations come back as a download link that expires after about 5 minutes. The agent saves it as an HTML file you can open in your browser.

## Checking the deployment on FastMCP Gateway

After each deploy, open your server in FastMCP Gateway:

1. **Deployments** must show your latest `main` commit as **Live**, on the `production` row. Failed rows from pull requests are expected, as explained above. If `production` failed, open its server logs, from the icons on the right, to see the Python error.

    ![The Deployments tab, with the production deployment live and the pull request previews failed](assets/5_4_4_gateway_deployments.png)

2. Run the prompts from [Using the deployed memory](#using-the-deployed-memory).
3. **Logs** lists each request with its status and duration. Every prompt must add at least one `tools/call` row. Click on a failed one to see its error.

    ![The Logs tab, with every request answered successfully](assets/5_4_4_gateway_logs.png)

## Teardown

Delete the server from FastMCP Gateway, within its **Settings** tab.

To tear down everything else too, continue in reverse order with the [memory pipeline](04_deploy_memory_pipeline_to_prefect_cloud.md#teardown), the [data pipeline](../ch03/03_deploying_prefect.md#teardown), and the [MongoDB Atlas cluster](../ch03/02_deploying_mongodb.md#teardown).
