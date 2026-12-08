# Chapter 2: Ingesting Your Data

## Guides

1. [Run It First](01_run_it_first.md), section 2.2.1

## Code

- [`sources/`](../sources): the source configs the data pipeline reads
- [`apps/memory/src/tree/entities/documents.py`](../apps/memory/src/tree/entities/documents.py): the document model
- [`apps/memory/src/tree/data/`](../apps/memory/src/tree/data): the per-source pipelines and the coordinator
- [`apps/memory/src/tree/config/default.yaml`](../apps/memory/src/tree/config/default.yaml): the app config

## Reference

- [`apps/memory/README.md`](../apps/memory/README.md): the memory app's configuration, commands and deployments

## Commands

The guides give the arguments each target needs.

- `make local-start`
- `make memory-signup`
- `make memory-run-data-pipeline`
- `make memory-check-db`
