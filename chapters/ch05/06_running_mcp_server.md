# Running the MCP server

The guide for running the Tree MCP server locally, or connecting to your deployed one, and using it from Claude Code, from Chapter 5. It assumes the local stack is up and that you went through [Running the memory pipeline](02_running_memory_pipeline.md).

## 1. Choose the environment and the user

If you come from the cloud guides, switch back to the local environment. Otherwise, the local server connects to your production database. It prints `Env target: local (.env)`:

```bash
make env-local
```

Set `TREE_USER_IDENTIFIER` in `.env` to the email you signed up with in [Base setup](../../setup/README.md#4-create-your-user), which `make memory-whoami` prints. **Replace `your-email@example.com`**, or every memory tool answers `No user with identifier ...`:

```bash
TREE_USER_IDENTIFIER=your-email@example.com
```

## 2. Connect Claude Code

Open Claude Code from the repository root. It starts the server by itself, as declared in [`.mcp.json`](../../.mcp.json):

```bash
claude
```

Accept the project's MCP servers when asked, then run `/mcp`. If Claude Code was already open, also reconnect `tree-memory` from there, as the server reads `.env` only when it starts.

Expected outcome: `tree-memory` shows as connected. It serves the local server while `make env-status` says `local`, and your deployed one after `make env-prod`, as shown in [step 4](#4-optional-connect-to-your-deployed-server).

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

The [`tree-memory`](../../.agents/skills/tree-memory/SKILL.md) skill teaches the agent how to use the memory tools. Only you can start it, so paste these prompts yourself, one at a time:

Ingest a local file:

```text
/tree-memory ingest the file data/notes/owning-your-context-layer.md
```

Expected outcome: a `source_uri` and a `flow_run_id`. The ingestion runs in the background, and the file becomes searchable after its run finishes at http://127.0.0.1:4200/dashboard. If the file is already in the memory, the agent reports a duplicate and runs nothing. If the run stays `Scheduled`, the worker is down: run `make local-start`.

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

Expected outcome: a 2D map opens in your browser, where every dot is a child chunk and every color is a cluster. The answer also warns you that the chunks you just ingested aren't on the map. They show up after the next `make memory-run-clustering-pipeline`.

## 4. Optional: Connect to your deployed server

If you deployed the server, as shown in [Deploying the MCP server](05_optional_deploying_mcp.md), connect to it instead. Claude Code, in the terminal or in the desktop app's Code tab, connects through the `tree-memory` entry of [`.mcp.json`](../../.mcp.json), and Pi through the same entry of [`.pi/mcp.json`](../../.pi/mcp.json). The active environment picks what it serves: the local server on `make env-local`, and your deployed server on `make env-prod`.

1. In FastMCP Gateway, click your name at the bottom left, then **API Keys** → **Create API Key**, and copy the key, `fmcp_...`. Use this personal key: a service-account key carries no email, so its calls fail with `configuration_error`.

    ![The API Keys panel from FastMCP Gateway](assets/5_4_4_gateway_api_keys.png)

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
5. Check it, from a terminal in this repository, with `pi mcp list` for Pi:

    ```bash
    claude mcp get tree-memory
    ```

    Expected output includes `Status: ✔ Connected`. It shows the same on `make env-local`, so the proof that your deployed server answers is the **Logs** tab, as shown below.

To go back to the local server, run `make env-local`, then reconnect `tree-memory` from `/mcp`.

> **Keep one connection to your memory.** If you also added your server as a custom connector in the desktop app, Claude Code lists it next to `tree-memory`, and you can't tell which one answers. Remove it, as shown below, or turn it off for this repository: run `/mcp` in a Code tab session, select the connector, and choose **Disable**.

### Using the deployed memory

With `make env-prod` active, run the prompts from [step 3](#3-use-the-memory). They behave the same, except:

- The ingestions run on Prefect Cloud. A source already in the memory comes back as a duplicate, and runs nothing.
- The pictures come as a download link that expires after about 5 minutes. Claude Code saves it as an HTML file you can open in your browser, while Pi may answer with the link only. To keep the links for longer, set `TREE_MCP__GRAPH_FILE_TTL_SECONDS` (default `300`) in FastMCP Gateway and redeploy.
- If the embedding map answers that no chunk has a 2D embedding, run `make memory-run-clustering-pipeline` on `make env-prod`.

Every prompt adds at least one `tools/call` row to the **Logs** tab from FastMCP Gateway. Click on a failed one to see its error:

![The Logs tab, with every request answered successfully](assets/5_4_4_gateway_logs.png)

### Claude desktop app chats

The chats can't read this repository, so they connect through a custom connector instead:

1. Open the **Plugins** page, then **Your plugins** → **Connectors** → **Add** → **Add custom connector**. On the web, it's [claude.ai/customize/connectors](https://claude.ai/customize/connectors) → **+ Add** → **Add custom connector**.
2. Paste your server's address, such as ours, `https://tree-memory.fastmcp.app/mcp`, and click **Continue**.
3. Name it `tree-memory`, set **Sign-in method** to **OAuth**, and click **Add**.
4. Sign in with your FastMCP Gateway account in the browser that opens.
5. In a chat, turn it on from **+** → **Connectors**.

To remove it, open the connector's **⋯** menu on the **Connectors** tab, and choose **Remove**.

### Python clients

Use your personal API key, `TREE_MEMORY_CLOUD_API_KEY`, as the bearer token.

## 5. Store your Claude Code sessions

When a Claude Code session ends in this repository, a hook from `.claude/settings.json` stores its text in the memory that `make env-status` shows, if it has at least 200 words. To turn it off, set `"disableAllHooks": true` in `.claude/settings.local.json`.

## Next steps

To use the memory from Pi instead of Claude Code, continue with [Running the MCP server from Pi](07_bonus_pi_mcp.md). To search the web from the command line, skip to [Searching and scraping the web from the CLI](08_bonus_web_search.md). To run the harness, skip to [Chapter 6](../ch06/README.md).
