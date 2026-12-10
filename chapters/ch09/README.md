# Chapter 9: Enhancing the Personal Assistant with a Unified Memory

## Quick start

Rebuild your memory in `graphrag` mode. It drops and rebuilds the memory of every user on the active environment, so check `make env-status` first.

```bash
export TREE_MEMORY__MODE=graphrag
make memory-reset-mode CONFIRM=yes
make memory-serve-workflows &
make memory-run-pipeline
```

## Guides

1. [Switching Memory Modes](01_switching_memory_modes.md)

## Code

- [`apps/memory/src/tree/memory/graph/`](../../apps/memory/src/tree/memory/graph): extraction, resolution, dedup, and consolidation
- [`apps/memory/src/tree/memory/pipeline.py`](../../apps/memory/src/tree/memory/pipeline.py): the memory pipeline

## Commands

The guides give the arguments each target needs.

- `make memory-reset-mode`
- `make memory-serve-workflows`
- `make memory-run-pipeline`

## Resources

Links for this chapter will be added here.
