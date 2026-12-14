# Running the MCP server

The guide for Chapter 5 on running the Tree MCP server locally and using it from Claude Code. It assumes the local stack from [Local setup](../../setup/README.md) is up and that you ran the memory pipeline from [Running the memory pipeline](02_running_memory_pipeline.md).

## 1. Choose the environment and the user

If you come from the cloud guides, switch back to the local environment. Otherwise, the local server connects to your production database:

```bash
make env-local
```

The local server reads the user from `TREE_USER_IDENTIFIER` in `.env`. Set it to the email you signed up with in [Local setup](../../setup/README.md#first-checks):

```bash
TREE_USER_IDENTIFIER=<your-email>
```

## 2. Connect Claude Code

You don't have to start the server yourself. The repo-root [`.mcp.json`](../../.mcp.json) declares it as `tree-memory-local`, and Claude Code starts it over stdio, as a subprocess. Open Claude Code from the repository root:

```bash
claude
```

Accept the project's MCP servers when asked, then run `/mcp`. `tree-memory-local` must show as connected. `tree-memory` is the deployed server, which fails to connect until you go through [Deploying the MCP server](07_deploying_mcp_server.md).

To check that the server starts outside of Claude Code, run `make memory-serve-mcp` and stop it with `Ctrl+C`.

## 3. Use the memory

The [`tree-memory`](../../.agents/skills/tree-memory/SKILL.md) skill teaches the agent which memory tools to call and in what order. Call it with `/tree-memory`, followed by what you want. Paste these prompts one at a time:

Ingest a local file:

```text
/tree-memory Using the tree-memory-local server, ingest the file data/notes/owning-your-context-layer.md
```

The agent reports the file's `source_uri` and a `flow_run_id`, which means the ingestion started in the background. Follow it at http://127.0.0.1:4200/dashboard. The file becomes searchable only after that run finishes.

Ingest an article:

```text
/tree-memory Using the tree-memory-local server, ingest https://www.anthropic.com/engineering/contextual-retrieval
```

You get the same kind of answer. If the article is already in your memory, the agent says it's a duplicate and nothing runs.

Search the memory:

```text
/tree-memory Using the tree-memory-local server, what do I know about context layers?
```

The agent answers in its own words, cites each claim as `[1]`, `[2]`, and ends with a list of references. The note you ingested above should be among them.

See how the memory is structured:

```text
/tree-memory Using the tree-memory-local server, show me the structure of my memory for "context engineering"
```

An interactive graph opens in your browser, linking each matching document to its parent and child chunks.

See the embedding map:

```text
/tree-memory Using the tree-memory-local server, show me the embedding map of my memory
```

A 2D map opens in your browser, where every dot is a child chunk and every color is a cluster. The answer starts with a warning that some chunks don't have a 2D embedding: these are the ones you just ingested. They show up after the next `make memory-run-clustering-pipeline`.

## 4. Store your Claude Code sessions

The repo-root `.claude/settings.json` wires Claude Code's `SessionEnd` hook to [`apps/memory/scripts/hook_session_end.py`](../../apps/memory/scripts/hook_session_end.py). When a session ends, it stores the session's text in the memory through the local MCP server.

- It skips transcripts under 200 words and never fails your session: it always exits 0.
- To turn it off, set `"disableAllHooks": true` in `.claude/settings.local.json`.

## Next steps

To use the memory from Pi instead of Claude Code, continue with [Running the MCP server from Pi](06_bonus_running_mcp_server_from_pi.md). To serve the same MCP server from the cloud, skip to [Deploying the MCP server](07_deploying_mcp_server.md).
