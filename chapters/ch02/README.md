# Chapter 2: Ingesting Your Data

## Quick start

Ingest ten Substack articles into MongoDB on the local Docker stack. No API keys needed. It assumes you went through [Local Setup](../../setup/README.md).

```bash
make env-local
make local-start
make memory-signup USER_IDENTIFIER=you@example.com   # use your own email
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
make memory-check-db
```

[Run It First](01_run_it_first.md) walks through what each command does.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 2, "Ingesting Your Data", of the book "Building Agentic Systems".

1. Read README.md, AGENTS.md, and chapters/ch02/README.md.
2. Check that the local setup from setup/README.md is done on my machine. If it is not,
   take me through it first.
3. Run the Quick start of chapters/ch02/README.md with me, then walk me through the chapter's
   guides in order. Ask before starting a guide marked Bonus.
4. After the run, show me the ingested documents in MongoDB and point me to the code
   listed under Code that produced them.
5. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
6. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
7. Use the local environment (make env-local). Ask before any step that deploys to the
   cloud or costs money.
```

## Guides

1. [Run It First](01_run_it_first.md), section 2.2.1

## Code

- [`sources/`](../../sources): the source configs the data pipeline reads
- [`apps/memory/src/tree/entities/documents.py`](../../apps/memory/src/tree/entities/documents.py): the document model
- [`apps/memory/src/tree/data/`](../../apps/memory/src/tree/data): the per-source pipelines and the coordinator
- [`apps/memory/src/tree/config/default.yaml`](../../apps/memory/src/tree/config/default.yaml): the app config

## Commands

The guides give the arguments each target needs.

- `make local-start`
- `make memory-signup`
- `make memory-run-data-pipeline`
- `make memory-check-db`

## Reference

- [`apps/memory/README.md`](../../apps/memory/README.md): the memory app's configuration, commands and deployments

## Resources

Links for this chapter will be added here.
