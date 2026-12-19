# Deploying the MCP server

> **Optional:** You can go through the whole book only by running locally, so deploying the full system to the cloud is optional. To skip it, continue with [Running the MCP server](07_running_mcp_server.md).

The guide for deploying the Tree MCP server to FastMCP Gateway (formerly Prefect Horizon), from Chapter 5, section `5.4.4` of the book. It assumes you ran the memory pipeline in the cloud, as shown in [Deploying the memory pipeline to Prefect Cloud](05_optional_deploying_memory.md).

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

## Giving access to someone else

Invite them to your FastMCP Gateway organization, then sign them up with the same email. It prints `Created user ...`:

```bash
make memory-signup USER_IDENTIFIER=their-email@example.com
```

This also makes them the current user. Switch back with `make memory-set-current-user USER_IDENTIFIER=your-email@example.com`.

## Teardown

Delete the server from FastMCP Gateway, within its **Settings** tab.

To tear down everything else too, continue in reverse order with the [memory pipeline](05_optional_deploying_memory.md#teardown), the [data pipeline](../ch03/03_optional_deploying_prefect.md#teardown), and the [MongoDB Atlas cluster](../ch03/02_optional_deploying_mongodb.md#teardown).

## Next steps

To connect Claude Code and Pi to your deployed server, continue with [Running the MCP server](07_running_mcp_server.md#4-optional-connect-to-your-deployed-server).
