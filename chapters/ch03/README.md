# Chapter 3: Running and deploying data pipelines

## Quick start

Run the offline pipeline as a backfill over the full source set, then ingest one URL on demand. It assumes the local stack and the user from [Base setup](../../setup/README.md), and the Bright Data keys from [Offline batch processing](01_offline_pipeline.md#running-the-backfill).

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/backfill.yaml"
make memory-run-data-pipeline MODE=online SOURCE="https://www.anthropic.com/engineering/building-effective-agents"
make memory-check-db
```

Expected outcome: both runs end with `Done. Flow completed successfully.`, and `tree.documents` grows to about 10,000.

The two optional guides move the same pipeline to the cloud.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 3, "Running and deploying data pipelines", of the book "Agent Engineering".

1. Read README.md, AGENTS.md, and chapters/ch03/README.md.
2. Run make check-setup. If it prints a [FAIL], apply the fix printed under it. If nothing
   is set up yet, take me through setup/README.md first.
3. Run the Quick start of chapters/ch03/README.md with me, then walk me through the chapter's
   guides in order. Ask before starting a guide marked Bonus or Optional.
4. The MongoDB Atlas and Prefect Cloud guides create cloud resources. Explain what each
   one creates before I decide to follow it.
5. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
6. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
7. Use the local environment (make env-local). Ask before any step that deploys to the
   cloud or costs money.
```

## Guides

1. [Offline batch processing: backfills and crons](01_offline_pipeline.md), section 3.1.2
2. Optional: [Deploying MongoDB](02_optional_deploying_mongodb.md), section 3.2
3. Optional: [Deploying Prefect](03_optional_deploying_prefect.md), section 3.3

## Code

- [`apps/memory/src/tree/orchestrator.py`](../../apps/memory/src/tree/orchestrator.py): the Prefect deployments
- [`apps/memory/src/tree/offline.py`](../../apps/memory/src/tree/offline.py) and [`online.py`](../../apps/memory/src/tree/online.py): the offline and online entry flows
- [`apps/memory/src/tree/data/online_pipeline.py`](../../apps/memory/src/tree/data/online_pipeline.py): on-demand ingestion
- [`apps/memory/deploy/atlas_cluster.py`](../../apps/memory/deploy/atlas_cluster.py): the MongoDB Atlas cluster
- [`apps/memory/deploy/prefect_pipelines_setup.py`](../../apps/memory/deploy/prefect_pipelines_setup.py): the Prefect Cloud setup
- [`docker-compose.yml`](../../docker-compose.yml): the local stack
- [`.github/workflows/cd.yml`](../../.github/workflows/cd.yml): the CD pipeline

## Commands

The guides give the arguments each target needs.

- `make env-local`
- `make env-prod`
- `make env-status`
- `make memory-run-data-pipeline`
- `make memory-atlas-up`
- `make memory-deploy-prefect-setup-up`

## Resources

### Learn more

- [Prefect Managed](https://docs.prefect.io/v3/how-to-guides/deployment_infra/managed): running flows on Prefect's infrastructure, with its static outbound IPs
- [Prefect work pools](https://docs.prefect.io/v3/concepts/work-pools): queues, priorities, and concurrency limits

### Tools and services

- [MongoDB Atlas](https://www.mongodb.com/products/platform/atlas-database): the managed MongoDB service
- [MongoDB source code](https://github.com/mongodb/mongo): for hosting it yourself
- [MongoDB Atlas provider for Terraform](https://registry.terraform.io/providers/mongodb/mongodbatlas/latest): managing Atlas as code
- [MongoDB Atlas provider for Pulumi](https://www.pulumi.com/registry/packages/mongodbatlas/): managing Atlas as code
- [MongoDB MCP server](https://github.com/mongodb-js/mongodb-mcp-server): giving your coding agent access to MongoDB
- [Prefect Cloud](https://www.prefect.io/): the managed Prefect service
- [Prefect source code](https://github.com/PrefectHQ/prefect): for hosting it yourself
- [Ruff](https://github.com/astral-sh/ruff): the Python formatter and linter that CI runs
