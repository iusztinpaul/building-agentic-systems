# Tree Memory

The memory half of **Tree: Your Rooted Personal Assistant**. A Python app that ingests documents from multiple sources, turns them into memory, indexes it for hybrid search on MongoDB, and exposes it over a [FastMCP](https://gofastmcp.com/) server.

Setup and usage follow the book, chapter by chapter: start from the [Table of contents](../../README.md#table-of-contents).

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Help me set up and run the memory app (apps/memory) of the book "Agent Engineering".

1. Read README.md, AGENTS.md, and apps/memory/README.md.
2. Take me through setup/README.md, then run the Quick start of chapters/ch02/README.md
   and chapters/ch05/README.md with me, in that order.
3. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
4. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
5. Use the local environment (make env-local). Ask before any step that deploys to the
   cloud or costs money.
```
