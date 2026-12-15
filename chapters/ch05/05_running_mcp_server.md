# Running the MCP server

The guide for running the Tree MCP server locally and using it from Claude Code, from Chapter 5. It assumes the local stack is up and that you went through [Running the memory pipeline](02_running_memory_pipeline.md).

## 1. Choose the environment and the user

If you come from the cloud guides, switch back to the local environment. Otherwise, the local server connects to your production database. It prints `Env target: local (.env)`:

```bash
make env-local
```

Set `TREE_USER_IDENTIFIER` in `.env` to the email you signed up with in [Base setup](../../setup/README.md#4-create-your-user), which `make memory-whoami` prints. With another value, such as the default `you@example.com`, every memory tool answers `No user with identifier ...` and suggests signing up that user. Fix the value instead:

```bash
TREE_USER_IDENTIFIER=<your-email>
```

## 2. Connect Claude Code

Open Claude Code from the repository root. It starts the server by itself, as declared in [`.mcp.json`](../../.mcp.json):

```bash
claude
```

Accept the project's MCP servers when asked, then run `/mcp`. If Claude Code was already open, also reconnect `tree-memory-local` from there, as the server reads `.env` only when it starts.

Expected outcome: `tree-memory-local` shows as connected. `tree-memory` is the deployed server, which fails to connect until you go through [Deploying the MCP server](07_optional_deploying_mcp.md).

If `tree-memory-local` fails, start it outside of Claude Code to see the error. Stop it with `Ctrl+C`:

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
/tree-memory Using the tree-memory-local server, ingest the file data/notes/owning-your-context-layer.md
```

Expected outcome: a `source_uri` and a `flow_run_id`. The ingestion runs in the background, and the file becomes searchable after its run finishes at http://127.0.0.1:4200/dashboard. If the file is already in the memory, the agent reports a duplicate and runs nothing.

Ingest an article, with the same outcome:

```text
/tree-memory Using the tree-memory-local server, ingest https://www.anthropic.com/engineering/contextual-retrieval
```

Search the memory:

```text
/tree-memory Using the tree-memory-local server, what do I know about context layers?
```

Expected outcome: an answer with citations, such as `[1]`, and a list of references that includes the note you ingested.

See how the memory is structured:

```text
/tree-memory Using the tree-memory-local server, show me the structure of my memory for "context engineering"
```

Expected outcome: an interactive graph opens in your browser, linking each matching document to its parent and child chunks.

See the embedding map:

```text
/tree-memory Using the tree-memory-local server, show me the embedding map of my memory
```

Expected outcome: a 2D map opens in your browser, where every dot is a child chunk and every color is a cluster. The answer also warns you that the chunks you just ingested aren't on the map. They show up after the next `make memory-run-clustering-pipeline`.

## 4. Store your Claude Code sessions

When a Claude Code session ends in this repository, a hook from `.claude/settings.json` stores its text in your local memory, if it has at least 200 words. To turn it off, set `"disableAllHooks": true` in `.claude/settings.local.json`.

## Next steps

To use the memory from Pi instead of Claude Code, continue with [Running the MCP server from Pi](06_bonus_pi_mcp.md). To serve the same MCP server from the cloud, skip to [Deploying the MCP server](07_optional_deploying_mcp.md). To stay local, skip to [Chapter 6](../ch06/README.md).
