# Tree — Coding-Agent Harness

The agent half of **Tree: Your Rooted Personal Assistant**. A minimal TypeScript coding agent (`tree` CLI, Bun + Ink) that pairs with the `tree-memory` MCP server in `apps/memory/`.

Setup and step-by-step instructions live in the [guides](../../README.md#guides). This file is the reference for the harness's commands, entry points, and gotchas. The code is the source of truth for everything else.

## Requirements

- Bun, a `GOOGLE_API_KEY` in the repo-root `.env`, and optionally `ripgrep` for the `grep` tool. See [Local Setup](../../guides/0_0_0_local_setup.md#prerequisites).
- For the memory tools: `make local-start` and `make memory-build`. Without them, the native tools still work.

## Quick start

```bash
make harness-install
PROMPT="what is 2+2?" make harness-run   # one-shot
make harness-dev                         # interactive REPL, requires a TTY
```

`make harness-help` lists every target.

## Modes

| Invocation | What it does |
|---|---|
| `PROMPT="..." make harness-run` | Streams the response to stdout and exits. |
| `make harness-run` | Interactive REPL. |
| `ARGS="--resume" make harness-run` | Lists the recent sessions of this directory. |
| `ARGS="--resume <id-prefix>" PROMPT="..." make harness-run` | Resumes that session. |
| `ARGS="--continue" PROMPT="..." make harness-run` | Resumes the most recent session. |
| `ARGS="--no-mcp" make harness-run` | Skips the MCP servers, useful when the infra is down. |

In the REPL, `/help` lists the slash commands, `/clear` resets the conversation, and `/resume` prints the recent sessions.

## Tools

- **Native:** `bash`, `read`, `write`, `edit`, `glob`, `grep`, `todo`, `task`.
- **MCP:** loaded at startup from the repo-root [`.mcp.json`](../../.mcp.json) and named `mcp__<server>__<name>`. The default config ships the `tree-memory` server ([tools](../memory/README.md#mcp-server)).

> **Gotcha.** Tools that write go through a permission prompt in the REPL: `[y]` once, `[a]` allow the pattern for the session, `[n]` deny. In one-shot mode they are allowed automatically.

## Sub-agents

The `task` tool spawns a sub-agent with a fresh conversation and a narrowed tool set:

| Type | Tools | Can spawn? |
|---|---|---|
| `general` | all | yes |
| `explore` | read, glob, grep, todo + read-only MCP tools | no |
| `plan` | read, glob, grep | no |

Each sub-agent is limited to depth 2, 5 minutes, and 30 tool calls.

## Sessions

Every session is saved as a JSONL transcript at `~/.tree/projects/<cwd-hash>/<session-id>.jsonl`, with sub-agents nested under their parent's id.

## Hooks

Shell hooks run at four points, configured in `./.tree/settings.json` (project, runs first) and `~/.tree/settings.json` (user):

```json
{
  "hooks": {
    "PreToolUse":       [ { "matcher": "bash:rm ",    "command": "./scripts/deny-rm.sh" } ],
    "PostToolUse":      [ { "matcher": "edit:./src/", "command": "./scripts/audit-edit.sh" } ],
    "UserPromptSubmit": [ { "command": "./scripts/rewrite-prompt.sh" } ],
    "Stop":             [ { "command": "echo 'session ended' >> ~/tree-activity.log" } ]
  }
}
```

A hook receives a JSON context on stdin. It blocks the call by exiting non-zero or printing `{ "decision": "block", "reason": "..." }`, and a `UserPromptSubmit` hook rewrites the prompt by printing `{ "prompt": "..." }`.

> **Gotcha.** A hook has 5 seconds. A timed-out hook counts as a block.

## Layout

```
apps/harness/src/
  index.tsx      # bin entry: argv, modes, Ink vs CLI
  app.tsx        # top-level Ink component
  agent/         # the agent loop + sub-agents
  tools/         # the native tools + registry
  mcp/           # .mcp.json loading, client, tool adapter
  session/       # JSONL transcripts + resume
  permissions/   # the permission policy + prompt
  hooks/         # hook config + runner
  ui/            # Ink components + slash commands
  client.ts      # Gemini SDK wrapper
```
