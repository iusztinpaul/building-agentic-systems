# Running the Harness

The guide for Chapter 6 on running `tree`, the coding-agent harness. It assumes [Local Setup](../../setup/README.md) is done.

## 1. Install It

The harness needs Bun and a `GOOGLE_API_KEY` in `.env`. `ripgrep` is optional and powers its `grep` tool.

```bash
make harness-install
```

The memory tools also need the local stack and the memory app: `make local-start` and `make memory-build`. Without them, the harness still runs with its native tools only.

## 2. Run It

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

## 4. Memory Tools

At startup, the harness reads the repo-root [`.mcp.json`](../../.mcp.json) and spawns the `tree-memory` MCP server, so the memory tools are available from the first prompt. [Running the MCP Server](../ch05/04_running_mcp_server.md) covers the server itself.

## 5. Sessions

Every session is saved as a JSONL transcript under `~/.tree/projects/<cwd-hash>/`, so you can read or resume it later.

## Next Steps

To run your own scripts around the agent's actions, continue with [Configuring Hooks](02_bonus_configuring_hooks.md).
