# Switching memory modes

This guide switches the memory from `rag` to `graphrag`. It assumes you went through [Running the memory pipeline](../ch05/02_running_memory_pipeline.md).

## 1. The two modes

Pick the mode with `memory.mode`:

- **`rag`**, the default, searches the chunks of your documents. It calls no LLM.
- **`graphrag`** also extracts entities and their relationships with an LLM, and uses them when it searches.

## 2. Switch

There is no migration between modes. You drop the memory of all users, then build it again for each one.

The extraction runs on Gemini, so it needs the `GOOGLE_API_KEY` from [Running the harness](../ch06/01_running_the_harness.md#1-install-it). Set the key and the mode in `.env`:

```bash
GOOGLE_API_KEY=your-google-api-key
TREE_MEMORY__MODE=graphrag
```

Restart the local stack, so the worker loads them:

```bash
make env-local
make local-restart
```

Dry run the reset, which prints the target, the mode, and the row counts. It ends with a `make` error on purpose:

```bash
make memory-reset-mode
```

> **Gotcha.** `CONFIRM=yes` drops the memory on the active environment, production included. Read the dry run's `env target:` line first.

Drop the memory. Your documents and users stay:

```bash
make memory-reset-mode CONFIRM=yes
```

Build your memory again, which calls Gemini once per parent chunk. For another user, add `USER_IDENTIFIER=their-email@example.com`:

```bash
make memory-run-memory-pipeline
```

## 3. Check

Search the memory as before:

```bash
make memory-search QUERY="AI agents"
```

See the entities and their relationships:

```bash
make memory-visualize-structure
```

To get the graph tools of the MCP server, restart your client, such as Claude Code or the harness.

## 4. Clean up duplicates

The same person or project can end up as two entities. Dream consolidation looks for such pairs every night at 4 AM UTC. To run it on demand:

```bash
make memory-run-dream-consolidation
```

By default, it only reports what it would change. To apply the changes, set `dream.dry_run: false` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) and [rebuild the worker](../../setup/02_the_local_stack.md#rebuilding-the-worker).

The pairs that the pipeline isn't sure about wait for your review. Go through them one by one, with the user id from `make memory-whoami`:

```bash
uv --directory apps/memory run python scripts/review_duplicates.py --user-id <user-id>
```

## Next steps

To train open-weight models, continue with [Chapter 10](../ch10/README.md).
