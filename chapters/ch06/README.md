# Chapter 6: Implementing your custom harness

## Quick start

Ask the harness about your memory. It needs [Bun](../../setup/03_optional_tools.md#bun-for-the-harness), the memory from [Chapter 5](../ch05/README.md), and two values in `.env`: a `GOOGLE_API_KEY` (step 1 of [Running the harness](01_running_the_harness.md#1-install-it)), and your email as `TREE_USER_IDENTIFIER` (step 1 of [Running the MCP server](../ch05/07_running_mcp_server.md#1-choose-the-environment-and-the-user)).

```bash
make harness-install
PROMPT="what do I have on AI agents in memory?" make harness-run
make harness-dev
```

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 6 of the book "Agent Engineering".
Read docs/agents/guiding-readers.md, then follow it through chapters/ch06/README.md.
```

## Guides

1. [Running the harness](01_running_the_harness.md)
2. Bonus: [Configuring hooks](02_bonus_configuring_hooks.md) (optional)

## Code

- [`apps/harness/src/agent/`](../../apps/harness/src/agent): the agent loop and sub-agents
- [`apps/harness/src/tools/`](../../apps/harness/src/tools): the native tools
- [`apps/harness/src/mcp/`](../../apps/harness/src/mcp): the MCP client
- [`apps/harness/src/permissions/`](../../apps/harness/src/permissions): the permission prompt
- [`apps/harness/src/hooks/`](../../apps/harness/src/hooks): the hooks runner
- [`apps/harness/src/session/`](../../apps/harness/src/session): the session transcripts

## Commands

The guides give the arguments each target needs.

- `make harness-install`
- `make harness-run`
- `make harness-dev`
- `make harness-help`

## Resources

Links for this chapter will be added here.
