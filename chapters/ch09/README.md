# Chapter 9: Enhancing the personal assistant with a unified memory

## Quick start

Rebuild your memory in `graphrag` mode. First, set `GOOGLE_API_KEY` and `TREE_MEMORY__MODE=graphrag` in `.env`. It drops and rebuilds the memory of every user on the active environment.

```bash
make env-local
make local-restart
make memory-reset-mode CONFIRM=yes
make memory-run-memory-pipeline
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
