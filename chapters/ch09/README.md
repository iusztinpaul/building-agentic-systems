# Chapter 9: Enhancing the personal assistant with a unified memory

## Quick start

Rebuild your memory in `graphrag` mode, running the commands one at a time. First, set `GOOGLE_API_KEY` (step 1 of [Running the harness](../ch06/01_running_the_harness.md#1-install-it)) and `TREE_MEMORY__MODE=graphrag` in `.env`. The third command is a dry run, which ends with a `make` error on purpose. The fourth one drops the memory of every user on the active environment, and the last one rebuilds yours with Gemini.

```bash
make env-local
make local-restart
make memory-reset-mode
make memory-reset-mode CONFIRM=yes
make memory-run-memory-pipeline
```

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 9 of the book "Agent Engineering".
Read docs/agents/guiding-readers.md, then follow it through chapters/ch09/README.md.
```

## Guides

1. [Switching memory modes](01_switching_memory_modes.md)

## Code

- [`apps/memory/src/tree/memory/graph/`](../../apps/memory/src/tree/memory/graph): extraction, resolution, dedup, and consolidation
- [`apps/memory/src/tree/memory/pipeline.py`](../../apps/memory/src/tree/memory/pipeline.py): the memory pipeline

## Commands

The guides give the arguments each target needs.

- `make memory-reset-mode`
- `make memory-run-memory-pipeline`
- `make memory-run-dream-consolidation`

## Resources

Links for this chapter will be added here.
