# Deploying the MCP server

> **Optional:** You can go through the whole book only by running locally, so deploying the full system to the cloud is optional. To skip it, continue with [Running the MCP server](06_running_mcp_server.md).

The guide for deploying the Tree MCP server to FastMCP Gateway (formerly Prefect Horizon), from Chapter 5, section `5.4.4` of the book. It assumes you ran the memory pipeline in the cloud, as shown in [Deploying the memory pipeline to Prefect Cloud](04_optional_deploying_memory.md).

## Deploying the server

FastMCP Gateway has no static IPs on its free plan. It still reaches the database, as [Deploying MongoDB](../ch03/02_optional_deploying_mongodb.md#3-create-the-cluster) opened the cluster to any IP.

1. Sign in at [horizon.prefect.io](https://horizon.prefect.io) with GitHub, give its GitHub App access to your fork, and select it. Your account's email must be the one you signed up with in [Deploying Prefect](../ch03/03_optional_deploying_prefect.md), as the server finds your user by it.
2. Pick a server name. It becomes your address: `https://<your-server-name>.fastmcp.app/mcp`. As each address is unique, and ours already uses `tree-memory`, pick another name, such as `tree-memory-<your-github-handle>`.
3. Set the entrypoint to `apps/memory/src/tree/mcp/server.py:mcp`.
4. Keep **Authentication** enabled. Without it, anyone can read and write your memory.
5. Add the environment variables. Copy the contents of `.env.prod`, without its `TREE_USER_IDENTIFIER` and `TREE_MEMORY_CLOUD_*` lines, paste them into the **Add variable** dialog, scoped to **Production**, and add these two:

    | Variable | Why |
    | --- | --- |
    | `MCP_SKIP_INDEX_BOOTSTRAP=true` | Creating the indexes takes longer than the 60 seconds a server has to start. The memory pipeline already created them |
    | `TREE_WORKING_DIR=/tmp/.tree` | The install directory is read-only |

6. Deploy.

From then on, every push to your fork's `main` redeploys the server. New environment variables also apply only after a redeploy. For example, if you change `PREFECT_API_KEY`, update it in FastMCP Gateway too and redeploy. Otherwise, every ingestion fails with `configuration_error`.

## Checking the deployment on FastMCP Gateway

In the **Deployments** tab, your latest `main` commit must show as **Live**, on the `production` row. If it failed, open its server logs, from the icons on the right. Failed rows from pull requests are expected, as only production is set up.

![The Deployments tab, with the production deployment live and the pull request previews failed](assets/5_4_4_gateway_deployments.png)

Check that the server answers and that it's protected:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST https://<your-server-name>.fastmcp.app/mcp
```

Expected output, as the request isn't signed in:

```text
401
```

## Connecting your clients

Claude Code, in the terminal or in the desktop app's Code tab, and Pi connect through the same `tree-memory` entry of [`.mcp.json`](../../.mcp.json). The active environment picks what it serves: the local server on `make env-local`, and your deployed server on `make env-prod`.

1. In FastMCP Gateway, create a personal API key, `fmcp_...`. A service-account key carries no email, so its calls fail with `configuration_error`.
2. Add your server's address and the key to `.env.prod`. For example, for our server, named `tree-memory`:

    ```bash
    TREE_MEMORY_CLOUD_URL=https://tree-memory.fastmcp.app/mcp
    TREE_MEMORY_CLOUD_API_KEY=fmcp_...
    ```

3. Switch to production:

    ```bash
    make env-prod
    ```

4. From this repository, start a new session of Claude Code, in the terminal or the desktop app's Code tab, or of Pi. In a session that was already open, reconnect `tree-memory` from `/mcp`.
5. Check it, from a terminal in this repository:

    ```bash
    claude mcp get tree-memory
    ```

    Expected output includes `Status: ✔ Connected`.

To go back to the local server, run `make env-local`, then reconnect `tree-memory` from `/mcp`.

> **Keep one connection to your memory.** If you also added your server as a custom connector in the desktop app, Claude Code lists it next to `tree-memory`, and you can't tell which one answers. Remove it, as shown below, or turn it off for this repository: run `/mcp` in a Code tab session, select the connector, and choose **Disable**.

### Optional: Claude desktop app chats

The chats can't read this repository, so they connect through a custom connector instead:

1. Open the **Plugins** page, then **Your plugins** → **Connectors** → **Add** → **Add custom connector**. On the web, it's [claude.ai/customize/connectors](https://claude.ai/customize/connectors) → **+ Add** → **Add custom connector**.
2. Paste your server's address, such as ours, `https://tree-memory.fastmcp.app/mcp`, and click **Continue**.
3. Name it `tree-memory`, set **Sign-in method** to **OAuth**, and click **Add**.
4. Sign in with your FastMCP Gateway account in the browser that opens.
5. In a chat, turn it on from **+** → **Connectors**.

To remove it, open the connector's **⋯** menu on the **Connectors** tab, and choose **Remove**.

### Optional: Python clients

Use your personal API key, `TREE_MEMORY_CLOUD_API_KEY`, as the bearer token.

### Giving access to someone else

Invite them to your FastMCP Gateway organization, then sign them up with the same email. It prints `Created user ...`:

```bash
make memory-signup USER_IDENTIFIER=their-email@example.com
```

This also makes them the current user. Switch back with `make memory-set-current-user USER_IDENTIFIER=your-email@example.com`.

## Using the deployed memory

With `make env-prod` active, paste these prompts into Claude Code, one at a time. In Pi, replace `/tree-memory` with `/skill:tree-memory`.

Ingest a local file:

```text
/tree-memory Ingest the file data/notes/owning-your-context-layer.md
```

Expected outcome: a `source_uri` and a `flow_run_id`. The file becomes searchable after its run finishes on Prefect Cloud.

Ingest an article, with the same outcome:

```text
/tree-memory Ingest https://www.anthropic.com/engineering/contextual-retrieval
```

Search the memory:

```text
/tree-memory What do I know about context layers?
```

Expected outcome: an answer with citations and a list of references.

See how the memory is structured:

```text
/tree-memory Show me the structure of my memory for "context engineering"
```

Expected outcome: a download link that expires after about 5 minutes. The agent saves it as an HTML file you can open in your browser. To keep the links for longer, set `TREE_MCP__GRAPH_FILE_TTL_SECONDS` (default `300`) in FastMCP Gateway and redeploy.

See the embedding map, with the same outcome:

```text
/tree-memory Show me the embedding map of my memory
```

If it answers that no chunk has a 2D embedding, run `make memory-run-clustering-pipeline` on `make env-prod`.

Every prompt adds at least one `tools/call` row to the **Logs** tab from FastMCP Gateway. Click on a failed one to see its error:

![The Logs tab, with every request answered successfully](assets/5_4_4_gateway_logs.png)

## Teardown

Delete the server from FastMCP Gateway, within its **Settings** tab.

To tear down everything else too, continue in reverse order with the [memory pipeline](04_optional_deploying_memory.md#teardown), the [data pipeline](../ch03/03_optional_deploying_prefect.md#teardown), and the [MongoDB Atlas cluster](../ch03/02_optional_deploying_mongodb.md#teardown).

## Next steps

To use the memory from Claude Code, continue with [Running the MCP server](06_running_mcp_server.md).
