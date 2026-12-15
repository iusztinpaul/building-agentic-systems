# Running the harness

The guide for Chapter 6 on running `tree`, the coding-agent harness. It assumes [Base setup](../../setup/README.md) is done.

## 1. Install it

The harness needs [Bun](../../setup/03_optional_tools.md#bun-for-the-harness) and a `GOOGLE_API_KEY` in `.env`, which you create in [Google AI Studio](https://aistudio.google.com/apikey). `ripgrep` is optional and powers its `grep` tool.

```bash
make harness-install
```

The memory tools also need the local stack, from `make local-start`, the memory from [Chapter 5](../ch05/README.md), and the `TREE_USER_IDENTIFIER` from [Running the MCP server](../ch05/05_running_mcp_server.md#1-choose-the-environment-and-the-user). Without the stack, the harness still runs with its native tools only.

## 2. Run it

| Command | What it does |
| --- | --- |
| `PROMPT="..." make harness-run` | Streams one answer to stdout and exits. |
| `make harness-dev` | Opens the interactive REPL. It needs a terminal. |
| `ARGS="--resume" make harness-run` | Lists the recent sessions of this directory. |
| `ARGS="--resume <id-prefix>" PROMPT="..." make harness-run` | Resumes that session. |
| `ARGS="--continue" PROMPT="..." make harness-run` | Resumes the most recent session. |
| `ARGS="--no-mcp" make harness-run` | Skips the MCP servers, for when the local stack is down. |

In the REPL, `/help` lists the slash commands, `/clear` resets the conversation, and `/resume` lists the recent sessions.

## 3. Permissions

In the REPL, tools that write ask first: `[y]` allows the call once, `[a]` allows that pattern for the session, and `[n]` denies it. The one-shot run allows them automatically.

## 4. Memory tools

At startup, the harness reads the repo-root [`.mcp.json`](../../.mcp.json) and spawns the local MCP server, `tree-memory-local`, so the memory tools are available from the first prompt. It skips the deployed `tree-memory`, as it supports only local servers. [Running the MCP server](../ch05/05_running_mcp_server.md) covers the server itself.

## 5. Sessions

Every session is saved as a JSONL transcript under `~/.tree/projects/<cwd-hash>/`, so you can read or resume it later.

## Next steps

To run your own scripts around the agent's actions, continue with [Configuring hooks](02_bonus_configuring_hooks.md). To add observability, skip to [Chapter 7](../ch07/README.md).
