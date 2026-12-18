# Deploying the MCP server

> **Optional:** You can go through the whole book only by running locally, so deploying the full system to the cloud is optional. To skip it, continue with [Chapter 6](../ch06/README.md).

The guide for deploying the Tree MCP server to FastMCP Gateway (formerly Prefect Horizon), from Chapter 5, section `5.4.4` of the book. It assumes you ran the memory pipeline in the cloud, as shown in [Deploying the memory pipeline to Prefect Cloud](04_optional_deploying_memory.md).

## Deploying the server

FastMCP Gateway has no static IPs on its free plan. It still reaches the database, as [Deploying MongoDB](../ch03/02_optional_deploying_mongodb.md#3-create-the-cluster) opened the cluster to any IP.

1. Sign in at [horizon.prefect.io](https://horizon.prefect.io) with GitHub, give its GitHub App access to your fork, and select it. Your account's email must be the one you signed up with in [Deploying Prefect](../ch03/03_optional_deploying_prefect.md), as the server finds your user by it.
2. Pick a server name. It becomes your address: `https://<your-server-name>.fastmcp.app/mcp`. As each address is unique, and ours already uses `tree-memory`, pick another name, such as `tree-memory-<your-github-handle>`.
3. Set the entrypoint to `apps/memory/src/tree/mcp/server.py:mcp`.
4. Keep **Authentication** enabled. Without it, anyone can read and write your memory.
5. Add the environment variables. Copy the contents of `.env.prod`, without its `TREE_USER_IDENTIFIER` line, paste them into the **Add variable** dialog, scoped to **Production**, and add these two:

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

> **Connect Claude through one option only: the terminal or the desktop app.** Each adds its own `tree-memory` server, with its own sign-in. With both, Claude Code lists two `tree-memory` servers, as it also loads your desktop app connectors, and you can't tell which one answers. To switch, remove the first one, as each option shows.

### Option A: Claude Code in the terminal

1. Add your server's address to both `.env` and `.env.prod`. For example, for our server, named `tree-memory`:

    ```bash
    TREE_MEMORY_CLOUD_URL=https://tree-memory.fastmcp.app/mcp
    ```

2. Open a terminal in this repository, where [direnv](../../setup/03_optional_tools.md#direnv-for-the-mcp-clients-and-the-cloud) loads the address. Without direnv, paste your address in place of `${TREE_MEMORY_CLOUD_URL:-https://set-tree-memory-cloud-url/mcp}` in [`.mcp.json`](../../.mcp.json).
3. Start `claude`, and approve the project's MCP servers when it asks.
4. Run `/mcp`, select `tree-memory`, and sign in with your FastMCP Gateway account in the browser that opens.
5. Check it:

    ```bash
    claude mcp get tree-memory
    ```

    Expected output includes `Status: ✔ Connected`.

To remove it, run `claude mcp logout tree-memory`.

### Option B: Claude desktop app

1. Open the **Plugins** page, then **Your plugins** → **Connectors** → **Add** → **Add custom connector**. On the web, it's [claude.ai/customize/connectors](https://claude.ai/customize/connectors) → **+ Add** → **Add custom connector**.
2. Paste your server's address, such as ours, `https://tree-memory.fastmcp.app/mcp`, and click **Continue**.
3. Name it `tree-memory`, set **Sign-in method** to **OAuth**, and click **Add**.
4. Sign in with your FastMCP Gateway account in the browser that opens.
5. In a chat, turn it on from **+** → **Connectors**. The Code tab loads it in every session.
6. In a Code tab session in this repository, run `/mcp`, select this repository's `tree-memory`, the one that asks you to sign in, and choose **Disable**. The app doesn't load `.env`, so that entry can't connect anyway, and disabling it leaves your connector as the only one.
7. Check it, in a new Code tab session:

    ```text
    /tree-memory working?
    ```

    Expected outcome: an answer citing passages from your memory.

To remove it, open the connector's **⋯** menu on the **Connectors** tab, and choose **Remove**.

### Pi

Pi reads the address from `.env`, so add it as in Option A, step 1. Start `pi`. Your browser opens to sign in on the first connection.

### Optional: Python clients

Use a personal FastMCP Gateway API key, `fmcp_...`, as the bearer token. A service-account key carries no email, so its calls fail with `configuration_error`.

### Giving access to someone else

Invite them to your FastMCP Gateway organization, then sign them up with the same email. It prints `Created user ...`:

```bash
make memory-signup USER_IDENTIFIER=their-email@example.com
```

This also makes them the current user. Switch back with `make memory-set-current-user USER_IDENTIFIER=your-email@example.com`.

## Using the deployed memory

Paste these prompts into Claude Code, one at a time. In Pi, replace `/tree-memory` with `/skill:tree-memory`.

Ingest a local file:

```text
/tree-memory Using the cloud tree-memory server, ingest the file data/notes/owning-your-context-layer.md
```

Expected outcome: a `source_uri` and a `flow_run_id`. The file becomes searchable after its run finishes on Prefect Cloud.

Ingest an article, with the same outcome:

```text
/tree-memory Using the cloud tree-memory server, ingest https://www.anthropic.com/engineering/contextual-retrieval
```

Search the memory:

```text
/tree-memory Using the cloud tree-memory server, what do I know about context layers?
```

Expected outcome: an answer with citations and a list of references.

See how the memory is structured:

```text
/tree-memory Using the cloud tree-memory server, show me the structure of my memory for "context engineering"
```

Expected outcome: a download link that expires after about 5 minutes. The agent saves it as an HTML file you can open in your browser. To keep the links for longer, set `TREE_MCP__GRAPH_FILE_TTL_SECONDS` (default `300`) in FastMCP Gateway and redeploy.

See the embedding map, with the same outcome:

```text
/tree-memory Using the cloud tree-memory server, show me the embedding map of my memory
```

If it answers that no chunk has a 2D embedding, run `make memory-run-clustering-pipeline` on `make env-prod`.

Every prompt adds at least one `tools/call` row to the **Logs** tab from FastMCP Gateway. Click on a failed one to see its error:

![The Logs tab, with every request answered successfully](assets/5_4_4_gateway_logs.png)

## Teardown

Delete the server from FastMCP Gateway, within its **Settings** tab.

To tear down everything else too, continue in reverse order with the [memory pipeline](04_optional_deploying_memory.md#teardown), the [data pipeline](../ch03/03_optional_deploying_prefect.md#teardown), and the [MongoDB Atlas cluster](../ch03/02_optional_deploying_mongodb.md#teardown).

## Next steps

To search the web from the command line, continue with [Searching and scraping the web from the CLI](08_bonus_web_search.md). To run the harness, skip to [Chapter 6](../ch06/README.md).
