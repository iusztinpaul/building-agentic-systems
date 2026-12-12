# Deploying the memory pipeline to Prefect Cloud

Guide on deploying the memory pipeline to Prefect Cloud, from Chapter 5, section `5.2.5` of the book.

Deploying the memory pipelines is similar to what we did for the data pipelines in [Deploying Prefect](../ch03/03_deploying_prefect.md). We use the same script, the same `tree-managed` work pool, and the same `.env.prod` file. The only thing that changes is the `GROUPS` argument.

## Before you deploy

The memory pipeline embeds every child chunk, so two things must be in place, as explained in [Setting up the memory pipeline](01_setup_memory_pipeline.md):

- `VOYAGE_API_KEY` holds its real value in `.env.prod`. An empty one is seeded blank, with only a warning.
- `voyage_rpm` in [apps/memory/src/tree/config/default.yaml](../../apps/memory/src/tree/config/default.yaml) matches your Voyage tier (`3` on a free key, `2000` with a payment method). The setup script creates the `voyage-embeddings` rate limit from it.

On top of Voyage embedding models, we also support hosting your own open-weight models, such as `voyage-4-nano` or `Qwen3-Embedding` (0.6B or 8B), on Modal. You can also configure any other model from Hugging Face. Still, for simplicity, we recommend Voyage for your first deployment. See the full guide at [Deploying embedding models on Modal](03_bonus_deploying_embedding_models_on_modal.md).

## Deploying with `GROUPS`

To deploy only the memory pipelines:

```bash
make env-prod
make memory-deploy-prefect-setup-up GROUPS=memory
```

`GROUPS=memory` deploys 3 pipelines: it selects `memory-extract-etl-worker` plus the two end-to-end pipelines. As `online-pipeline` and `offline-pipeline` span both data and memory, they belong to both groups. Thus, if you already ran the setup with `GROUPS=data`, the only new deployment is `memory-extract-etl-worker`. Indexing has no deployment of its own, as it runs as a subflow.

To deploy everything, drop `GROUPS` completely:

```bash
make memory-deploy-prefect-setup-up
```

That deploys all 4 core deployments: `data-etl-worker`, `memory-extract-etl-worker`, `online-pipeline`, `offline-pipeline`. The command is idempotent, so you can safely run it on top of your data deployments.

The other commands take `GROUPS` the same way:

```bash
make memory-deploy-prefect-setup-update GROUPS=memory
make memory-deploy-prefect-setup-status
```

## Running the memory pipeline in the cloud

With `.env.prod` active, the same commands from the local setup now run on Prefect Cloud. Run data -> ingestion -> indexing:

```bash
make memory-run-pipeline SOURCE_FILE="sources/backfill.yaml"
```

Or, if the documents are already in Atlas from Chapter 3, run only the memory side.

Ingestion:

```bash
make memory-run-memory-pipeline
```

Indexing:

```bash
make memory-run-indexing-pipeline
```

**Check:** confirm the memory landed in the cloud database:

```bash
make memory-check-db
```

## Teardown

To delete the memory deployments from Prefect Cloud, run the command below. It also deletes `online-pipeline` and `offline-pipeline`, as they belong to both groups. The next `...-up` puts them back. Your data stays in Atlas.

```bash
make memory-deploy-prefect-setup-down GROUPS=memory
```

## Next steps

To run the MCP server locally, continue with [Running the MCP server](05_running_mcp_server.md).
