# Deploying the memory pipeline to Prefect Cloud

> **Optional:** The whole book also runs locally. To skip the cloud deployment, continue with [Running the MCP server](07_running_mcp_server.md).

This guide follows section `5.2.5` of the book. It assumes you went through [Deploying Prefect](../ch03/03_optional_deploying_prefect.md).

## Before you deploy

- Set `VOYAGE_API_KEY` in `.env.prod`, as shown in [Setting up the memory pipeline](01_setup_memory_pipeline.md).
- On a free Voyage key, also set `embedding_rpm: 3` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml).

## Deploying with `GROUPS`

Switch to production, which prints `Env target: prod (.env.prod)`:

```bash
make env-prod
```

Deploy the memory pipelines, which takes 1 to 2 minutes:

```bash
make memory-deploy-prefect-setup-up GROUPS=memory
```

Expected output, at the end:

```text
Deployed memory-extract-etl-worker to tree-managed
Deployed online-pipeline to tree-managed
Deployed offline-pipeline to tree-managed
Deployed 3 pipeline(s) to tree-managed.
```

To deploy the data pipelines too, drop `GROUPS`.

Check the deployments:

```bash
make memory-deploy-prefect-setup-status
```

Expected outcome: it lists `data-etl-worker`, `memory-extract-etl-worker`, `online-pipeline`, and `offline-pipeline`, all with `work_pool=tree-managed`.

## Running the memory pipeline in the cloud

Process the documents from Chapter 3, which takes about 8 minutes on Tier 1:

```bash
make memory-run-memory-pipeline
```

Expected output, at the end of the logs:

```text
Done. Flow completed successfully.
```

To run the data pipeline too, use `make memory-run-pipeline SOURCE_FILE="sources/backfill.yaml"` instead.

Check that the memory landed in Atlas:

```bash
make memory-check-db
```

Expected output, among the other collections. Your numbers will differ a little:

```text
tree.documents: 10228 docs
tree.memory: 35337 docs
```

Cluster the embeddings, so the deployed MCP server can draw the embedding map. The run takes about 10 minutes and ends with `Done. Flow completed successfully.`:

```bash
make memory-run-clustering-pipeline
```

## Teardown

Delete the memory deployments from Prefect Cloud. Your data stays in Atlas. The command asks you to confirm, then prints `Tore down the memory deployments.`:

```bash
make memory-deploy-prefect-setup-down GROUPS=memory
```

It also deletes `online-pipeline` and `offline-pipeline`. To restore them for the data pipelines, run `make memory-deploy-prefect-setup-up GROUPS=data`.

## Next steps

To serve the memory from the cloud too, continue with [Deploying the MCP server](06_optional_deploying_mcp.md). To stay local, skip to [Running the MCP server](07_running_mcp_server.md).
