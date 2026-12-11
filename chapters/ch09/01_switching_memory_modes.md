# Switching Memory Modes

The guide for Chapter 9 on switching the memory from `rag` to `graphrag`. It assumes you ran the memory pipeline from [Setting Up the Memory Pipeline](../ch05/01_setup_memory_pipeline.md).

## 1. The Two Modes

`memory.mode` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) decides how much of the memory pipeline runs:

- **`rag`** (default): document, parent chunk, and child chunk rows, searched with hybrid search.
- **`graphrag`**: the same rows, plus the entities and relationships an LLM extracts from them, and graph expansion at search time.

## 2. Switch

There is no migration between modes. Switching resets the memory and ingests everything again, for all users:

```bash
export TREE_MEMORY__MODE=graphrag     # or set memory.mode in default.yaml
make memory-reset-mode                # dry run: prints the target, the mode, and the row counts
make memory-reset-mode CONFIRM=yes    # drops `memory` and `memory_clusters`, keeps `documents` and `users`
make memory-serve-workflows &         # serves the pipelines in this mode
make memory-run-pipeline              # every document is pending again
```

> **Gotcha.** `CONFIRM=yes` drops on whichever environment is active, production included. Read the dry run's `env target:` line first.

## 3. Check

Search the memory as before. In `graphrag`, the MCP server also registers the graph tools:

```bash
make memory-search QUERY="AI agents"
make memory-visualize-structure
```
