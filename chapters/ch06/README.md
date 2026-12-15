# Chapter 6: Implementing your custom harness

## Quick start

Ask the harness about your memory. It needs [Bun](../../setup/03_optional_tools.md#bun-for-the-harness), a `GOOGLE_API_KEY` in `.env`, and the local stack from [Base setup](../../setup/README.md).

```bash
make harness-install
PROMPT="what do I have on AI agents in memory?" make harness-run
make harness-dev
```

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 6, "Implementing your custom harness", of the book "Agent Engineering".

1. Read README.md, AGENTS.md, and chapters/ch06/README.md.
2. Run make check-setup. If it prints a [FAIL], apply the fix printed under it. If nothing
   is set up yet, take me through setup/README.md first.
3. Run the Quick start of chapters/ch06/README.md with me, then walk me through the
   chapter's guides in order. Ask before starting a guide marked Bonus.
4. The memory tools need a memory. If I have none, offer to run the Quick start of
   chapters/ch05/README.md first.
5. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
6. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
7. Use the local environment (make env-local). Ask before any step that deploys to the
   cloud or costs money.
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
