# Setting up the memory pipeline

This guide follows section `5.2` of the book.

The default embedding model is Voyage AI's `voyage-4`, which you access through MongoDB Atlas.

## 1. Get a Voyage API key from MongoDB Atlas

If you skipped the cloud guides, first create a free MongoDB Atlas account and a project, as in [Deploying MongoDB](../ch03/02_optional_deploying_mongodb.md#1-create-the-credentials). You don't need the rest of that guide.

In your Atlas project, select **AI Model APIs**, click **Create model API key**, name it `tree-voyage`, and copy it ([MongoDB docs](https://www.mongodb.com/docs/voyageai/management/api-keys/)). Atlas shows it only once. A key from the standalone Voyage dashboard doesn't work.

![Creating the `tree-voyage` model API key in Atlas](assets/5_2_1_atlas_voyage_key.png)

Add it to `.env`, and to `.env.prod` if you also run in the cloud:

```bash
VOYAGE_API_KEY=your-voyage-api-key
```

Switch to the local environment, which prints `Env target: local (.env)`:

```bash
make env-local
```

Recreate the containers, so the worker loads the key:

```bash
make local-restart
```

Expected outcome: `docker ps` lists the four `tree-*` containers again.

## 2. Match the rate limit to your key

The limits of your Voyage key decide how fast the pipeline runs. [Costs](../../README.md#costs) lists the numbers.

**On Tier 1**, there is nothing to change. Skip to the [next guide](02_running_memory_pipeline.md).

**On a free key**, create the limit on your local Prefect server, so the pipelines stay under it:

```bash
PREFECT_API_URL=http://127.0.0.1:4200/api uv --directory apps/memory run prefect gcl create embedding-requests --limit 3 --slot-decay-per-second 0.05
```

Expected output:

```text
Created global concurrency limit with name 'embedding-requests' and ID '0fb8d561-...'.
```

In the cloud, the deployment creates the limit from `embedding_rpm`, as shown in [Deploying the memory pipeline](05_optional_deploying_memory.md#before-you-deploy).

## 3. Recommended: add a payment method

Add a payment method to your Atlas organization's billing to move your key to Tier 1 ([rate limits](https://www.mongodb.com/docs/voyageai/management/rate-limits/)). The full backfill fits within the [free tokens](../../README.md#costs). Past them, it costs about $0.18.

If you created the free limit before, update it:

```bash
PREFECT_API_URL=http://127.0.0.1:4200/api uv --directory apps/memory run prefect gcl update embedding-requests --limit 2000 --slot-decay-per-second 33.33
```

Expected output:

```text
Updated global concurrency limit with name 'embedding-requests'.
```

In the cloud, set `embedding_rpm` back to `2000` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) and run `make memory-deploy-prefect-setup-up` again.

If you prefer not to add a payment method, you can [host your own embedding model on Modal](03_bonus_modal_embeddings.md).

## Next steps

To run the memory pipeline, continue with [Running the memory pipeline](02_running_memory_pipeline.md).
