# Switching memory modes

The guide for Chapter 9 on switching the memory from `rag` to `graphrag`. It assumes you ran the memory pipeline from [Running the memory pipeline](../ch05/02_running_memory_pipeline.md).

## 1. The two modes

`memory.mode` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) decides how much of the memory pipeline runs:

- **`rag`** (default): document, parent chunk, and child chunk rows, searched with hybrid search.
- **`graphrag`**: the same rows, plus the entities and relationships an LLM extracts from them, and graph expansion at search time.

## 2. Switch

There is no migration between modes. Switching drops the memory of all users. Then, each user builds theirs again.

The extraction runs on Gemini, so it needs the `GOOGLE_API_KEY` from [Running the harness](../ch06/01_running_the_harness.md#1-install-it). Set the key and the mode in `.env`, where the pipelines and the local MCP server both read them:

```bash
GOOGLE_API_KEY=your-google-api-key
TREE_MEMORY__MODE=graphrag
```

Restart the local stack, so the worker picks them up:

```bash
make env-local
make local-restart
```

Dry run the reset, which prints the target, the mode, and the row counts. It ends with a `make` error on purpose, as nothing was dropped:

```bash
make memory-reset-mode
```

Drop `memory` and `memory_clusters`. It keeps `documents` and `users`:

```bash
make memory-reset-mode CONFIRM=yes
```

Build your memory again from the documents you already have, which calls Gemini once per parent chunk. The dry run's `become pending` count covers all users. For another user, add `USER_IDENTIFIER=their-email@example.com`:

```bash
make memory-run-memory-pipeline
```

It warns that `TREE_MEMORY__MODE` is ignored in your shell. That's expected, as the worker has its own copy from `.env`.

> **Gotcha.** `CONFIRM=yes` drops on whichever environment is active, production included. Read the dry run's `env target:` line first.

## 3. Check

Search the memory as before:

```bash
make memory-search QUERY="AI agents"
```

See the entities and their relationships:

```bash
make memory-visualize-structure
```

In `graphrag`, the MCP server also registers the graph tools. Restart your client, such as Claude Code or the harness, to get them.

## 4. Clean up duplicates

The same person or project can end up as two entities. Dream consolidation looks for such pairs across the whole memory. It runs every night at 4 AM UTC, or on demand:

```bash
make memory-run-dream-consolidation
```

It ships with `dream.dry_run: true` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml), so it only reports what it would change. To apply the changes, set it to `false` and [rebuild the worker](../../setup/02_the_local_stack.md#rebuilding-the-worker).

The pairs the pipeline isn't sure about wait for your review. Go through them one by one, with the user id printed by `make memory-whoami`:

```bash
uv --directory apps/memory run python scripts/review_duplicates.py --user-id <user-id>
```

## Next steps

To train open-weight models, continue with [Chapter 10](../ch10/README.md).
