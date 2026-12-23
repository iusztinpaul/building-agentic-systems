# Running the harness

This guide runs `tree`, the coding-agent harness. It assumes you went through [Base setup](../../setup/README.md).

## 1. Install it

The harness needs [Bun](../../setup/03_optional_tools.md#bun-for-the-harness) and a `GOOGLE_API_KEY` in `.env`, which you create in [Google AI Studio](https://aistudio.google.com/apikey). `ripgrep` is optional, but the harness's `grep` tool doesn't work without it.

```bash
make harness-install
```

The memory tools also need the local stack, from `make local-start`, the memory from [Chapter 5](../ch05/README.md), and the `TREE_USER_IDENTIFIER` from [Running the MCP server](../ch05/07_running_mcp_server.md#1-choose-the-environment-and-the-user). Without the stack, the harness runs with its native tools only.

## 2. Run it

| Command | What it does |
| --- | --- |
| `PROMPT="..." make harness-run` | Streams one answer to stdout and exits. |
| `make harness-dev` | Opens the interactive REPL. It needs a terminal. |
| `ARGS="--resume" make harness-run` | Lists the recent sessions of this directory. |
| `ARGS="--resume <id-prefix>" PROMPT="..." make harness-run` | Resumes that session. |
| `ARGS="--continue" PROMPT="..." make harness-run` | Resumes the most recent session. |
| `ARGS="--no-mcp" make harness-run` | Skips the MCP servers, for when the local stack is down. |

In the REPL, type `/help` to list the slash commands.

## 3. Permissions

In the REPL, tools that write ask first. `[y]` allows the call once, `[a]` allows that pattern for the session, and `[n]` denies it. A one-shot run, with `PROMPT`, allows every call without asking.

## 4. Sessions

To read a past session, open its JSONL transcript under `~/.tree/projects/<cwd-hash>/`.

## Next steps

To run your own scripts around the agent's actions, continue with [Configuring hooks](02_bonus_configuring_hooks.md). To add observability, skip to [Chapter 7](../ch07/README.md).
