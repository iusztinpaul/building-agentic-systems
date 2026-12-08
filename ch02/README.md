# Chapter 2: Ingesting Your Data

## Quick start

Ingest ten Substack articles into MongoDB on the local Docker stack. No API keys needed. It assumes you went through [Local Setup](../setup/README.md).

```bash
make env-local
make local-start
make memory-signup USER_IDENTIFIER=you@example.com   # use your own email
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
make memory-check-db
```

[Run It First](01_run_it_first.md) walks through what each command does.

## Guides

1. [Run It First](01_run_it_first.md), section 2.2.1

## Code

- [`sources/`](../sources): the source configs the data pipeline reads
- [`apps/memory/src/tree/entities/documents.py`](../apps/memory/src/tree/entities/documents.py): the document model
- [`apps/memory/src/tree/data/`](../apps/memory/src/tree/data): the per-source pipelines and the coordinator
- [`apps/memory/src/tree/config/default.yaml`](../apps/memory/src/tree/config/default.yaml): the app config

## Commands

The guides give the arguments each target needs.

- `make local-start`
- `make memory-signup`
- `make memory-run-data-pipeline`
- `make memory-check-db`

## Reference

- [`apps/memory/README.md`](../apps/memory/README.md): the memory app's configuration, commands and deployments

## Resources

Links for this chapter will be added here.
