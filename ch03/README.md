# Chapter 3: Operating the Pipelines

## Guides

1. [Offline Batch Processing: Backfills and Crons](01_offline_pipeline.md), section 3.1.2
2. [Deploying MongoDB](02_deploying_mongodb.md), section 3.2
3. [Deploying Prefect](03_deploying_prefect.md), section 3.3

## Code

- [`apps/memory/src/tree/orchestrator.py`](../apps/memory/src/tree/orchestrator.py): the Prefect deployments
- [`apps/memory/src/tree/offline.py`](../apps/memory/src/tree/offline.py) and [`online.py`](../apps/memory/src/tree/online.py): the offline and online entry flows
- [`apps/memory/src/tree/data/online_pipeline.py`](../apps/memory/src/tree/data/online_pipeline.py): on-demand ingestion
- [`apps/memory/deploy/atlas_cluster.py`](../apps/memory/deploy/atlas_cluster.py): the MongoDB Atlas cluster
- [`apps/memory/deploy/prefect_pipelines_setup.py`](../apps/memory/deploy/prefect_pipelines_setup.py): the Prefect Cloud setup
- [`docker-compose.yml`](../docker-compose.yml): the local stack
- [`.github/workflows/cd.yml`](../.github/workflows/cd.yml): the CD pipeline

## Reference

- [`apps/memory/README.md`](../apps/memory/README.md): the memory app's configuration, commands and deployments

## Commands

The guides give the arguments each target needs.

- `make env-local`
- `make env-prod`
- `make env-status`
- `make memory-run-data-pipeline`
- `make memory-atlas-up`
- `make memory-deploy-prefect-setup-up`
