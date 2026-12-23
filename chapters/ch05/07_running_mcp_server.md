# Running the MCP server

This guide follows section `5.5.1` of the book. It assumes the local stack is up and that you went through [Running the memory pipeline](02_running_memory_pipeline.md).

## 1. Choose the environment and the user

If you come from the cloud guides, switch back to the local environment, which prints `Env target: local (.env)`:

```bash
make env-local
```

Set `TREE_USER_IDENTIFIER` in `.env` to the email you signed up with in [Base setup](../../setup/README.md#4-create-your-user), which `make memory-whoami` prints. **Replace `your-email@example.com`**, or every memory tool answers `No user with identifier ...`:

```bash
TREE_USER_IDENTIFIER=your-email@example.com
```

## 2. Connect Claude Code

Open Claude Code from the repository root:

```bash
claude
```

Accept the project's MCP servers when asked, then run `/mcp`. If Claude Code was already open, also reconnect `tree-memory` from there, as the server reads `.env` only when it starts.

Expected outcome: `tree-memory` shows as connected.

If `tree-memory` fails, start it outside of Claude Code to see the error. Stop it with `Ctrl+C`:

```bash
make memory-serve-mcp
```

Expected output, among the logs:

```text
MCP server ready (database=tree, ...)
Starting MCP server 'Tree Memory' with transport 'stdio'
```

## 3. Use the memory

Only you can start the [`tree-memory`](../../.agents/skills/tree-memory/SKILL.md) skill, so paste these prompts yourself, one at a time.

Ingest a local file:

```text
/tree-memory ingest the file data/notes/owning-your-context-layer.md
```

Expected outcome: a `source_uri` and a `flow_run_id`. The file becomes searchable after its run finishes at http://127.0.0.1:4200/dashboard. If the file is already in the memory, the agent reports a duplicate. If the run stays `Scheduled`, the worker is down, so run `make local-start`.

Ingest an article, with the same outcome:

```text
/tree-memory ingest https://www.anthropic.com/engineering/contextual-retrieval
```

Search the memory:

```text
/tree-memory what do I know about context layers?
```

Expected outcome: an answer with citations, such as `[1]`, and a list of references that includes the note you ingested.

See how the memory is structured:

```text
/tree-memory show me the structure of my memory for "context engineering"
```

Expected outcome: an interactive graph opens in your browser, linking each matching document to its parent and child chunks.

See the embedding map:

```text
/tree-memory show me the embedding map of my memory
```

Expected outcome: the map from [Running the memory pipeline](02_running_memory_pipeline.md#3-visualizing-the-memory) opens in your browser. The answer also warns you that the chunks you just ingested aren't on it. They show up after the next `make memory-run-clustering-pipeline`.

## 4. Optional: Connect to your deployed server

If you deployed the server, as shown in [Deploying the MCP server](06_optional_deploying_mcp.md), you can connect Claude Code and Pi to it. Their `tree-memory` server is the local one on `make env-local`, and your deployed one on `make env-prod`.

1. In FastMCP Gateway, click your name at the bottom left, then **API Keys** → **Create API Key**, and copy the key, `fmcp_...`. Don't use a service-account key. It carries no email, so its calls fail with `configuration_error`.

    ![The API Keys panel from FastMCP Gateway](assets/5_4_4_gateway_api_keys.png)

2. Add your server's address and the key to `.env.prod`:

    ```bash
    TREE_MEMORY_CLOUD_URL=https://<your-server-name>.fastmcp.app/mcp
    TREE_MEMORY_CLOUD_API_KEY=fmcp_...
    ```

3. Switch to production:

    ```bash
    make env-prod
    ```

4. From this repository, start a new session of Claude Code, in the terminal or the desktop app's Code tab, or of Pi. In a session that was already open, reconnect `tree-memory` from `/mcp`.
5. Check it from a terminal in this repository. For Pi, use `pi mcp list` instead:

    ```bash
    claude mcp get tree-memory
    ```

    Expected output includes `Status: ✔ Connected`. It shows the same on `make env-local`. To confirm that your deployed server answers, use the **Logs** tab, as shown below.

To go back to the local server, run `make env-local`, then reconnect `tree-memory` from `/mcp`.

> **Keep one connection to your memory.** If you also added your server as a custom connector in the desktop app, Claude Code lists it next to `tree-memory`, and you can't tell which one answers. Remove it, as shown below, or turn it off for this repository. To turn it off, run `/mcp` in a Code tab session, select the connector, and choose **Disable**.

### Using the deployed memory

With `make env-prod` active, run the prompts from [step 3](#3-use-the-memory). They behave the same, except:

- The ingestions run on Prefect Cloud.
- The pictures come as a download link that expires after about 5 minutes. Claude Code and Pi save it as an HTML file you can open in your browser. To keep the links for longer, set `TREE_MCP__GRAPH_FILE_TTL_SECONDS` (default `300`) in FastMCP Gateway and redeploy.
- If the embedding map answers that no chunk has a 2D embedding, run `make memory-run-clustering-pipeline` on `make env-prod`.

Every prompt adds at least one `tools/call` row to the **Logs** tab from FastMCP Gateway. Click on a failed one to see its error:

![The Logs tab, with every request answered successfully](assets/5_4_4_gateway_logs.png)

### Claude desktop app chats

The chats can't read this repository, so they need a custom connector:

1. Open the **Plugins** page, then **Your plugins** → **Connectors** → **Add** → **Add custom connector**. On the web, it's [claude.ai/customize/connectors](https://claude.ai/customize/connectors) → **+ Add** → **Add custom connector**.
2. Paste your server's address, `https://<your-server-name>.fastmcp.app/mcp`, and click **Continue**.
3. Name it `tree-memory`, set **Sign-in method** to **OAuth**, and click **Add**.
4. Sign in with your FastMCP Gateway account in the browser that opens.
5. In a chat, turn it on from **+** → **Connectors**.

To remove it, open the connector's **⋯** menu on the **Connectors** tab, and choose **Remove**.

### Python clients

Use your personal API key, `TREE_MEMORY_CLOUD_API_KEY`, as the bearer token.

## 5. Store your Claude Code sessions

When a Claude Code session with at least 200 words ends in this repository, a hook stores its text in the memory of the active environment. To turn the hook off, set `"disableAllHooks": true` in `.claude/settings.local.json`.

## Next steps

To use the memory from Pi instead of Claude Code, continue with [Running the MCP server from Pi](08_bonus_pi_mcp.md). To search the web from the command line, skip to [Searching and scraping the web from the CLI](09_bonus_web_search.md). To run the harness, skip to [Chapter 6](../ch06/README.md).
