# Tree harness

The agent half of **Tree: Your Rooted Personal Assistant**. A minimal TypeScript coding agent (the `tree` CLI, built with Bun and Ink) that queries, explores, and writes to the memory of [`apps/memory/`](../memory) over MCP.

Setup and usage follow the book, chapter by chapter: start from the [Table of contents](../../README.md#table-of-contents).

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Help me set up and run the harness (apps/harness) of the book "Agent Engineering".

1. Read README.md, AGENTS.md, and chapters/ch06/README.md.
2. Run make check-setup. If it prints a [FAIL], apply the fix printed under it. If nothing
   is set up yet, take me through setup/README.md first.
3. Run the Quick start of chapters/ch06/README.md with me, then walk me through its guides
   in order. Ask before starting a guide marked Bonus or Optional.
4. The memory tools need a memory. If I have none, offer to run the Quick start of
   chapters/ch05/README.md first.
5. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
6. Never ask me to paste a secret into the chat, and never print the contents of .env.
```
