# Setting up the memory pipeline

Guide on getting the embedding model's API key and setting its rate limits, from Chapter 5, section `5.2` of the book.

The data pipeline from Chapter 2 needed nothing beyond Docker. The memory pipeline is different: it embeds every child chunk, so an embedding model is mandatory. We use Voyage AI's `voyage-4`, which you access through your MongoDB Atlas account.

## 1. Get a Voyage API key from MongoDB Atlas

Voyage AI is part of MongoDB, so you create the key inside the same Atlas account you set up in Chapter 3. In your Atlas project, select **AI Model APIs** in the navigation bar, click **Create model API key**, name it `tree-voyage`, and copy it ([MongoDB docs](https://www.mongodb.com/docs/voyageai/management/api-keys/)). Atlas shows the key only once, so store it right away.

![Creating the `tree-voyage` model API key in Atlas](assets/5_2_1_atlas_voyage_key.png)

Add it to your `.env` (and `.env.prod` if you also run in the cloud):

```bash
VOYAGE_API_KEY=your-voyage-api-key
```

The key must come from Atlas, not from the standalone Voyage dashboard: our clients call `https://ai.mongodb.com/v1/embeddings`, which only accepts Atlas-issued keys.

If the local stack is already running, recreate the containers so the worker picks up the new key:

```bash
make env-local
make local-restart
```

## 2. Match the rate limit to your key

Without a payment method, Voyage caps your key at **3 requests per minute and 10K tokens per minute**. That is enough for `sources/light.yaml` (the ~10 Substack articles from Chapter 2), but not for the full backfill.

Our pipelines respect that cap through `voyage_rpm` in [apps/memory/src/tree/config/default.yaml](../../apps/memory/src/tree/config/default.yaml). The repository ships with the paid value active and the free one commented out. On a free key, swap them:

```yaml
concurrency:
  voyage_rpm: 3      # free tier, no payment method
  # voyage_rpm: 2000 # Tier 1, after adding a payment method
```

`voyage_rpm` drives a Prefect global concurrency limit called `voyage-embeddings` that every flow run shares. In the cloud, `make memory-deploy-prefect-setup-up` creates it from the YAML. Locally, nothing creates it for you, so create it once on your local Prefect server with the same numbers (3 slots, each freed after 20 s, so 3 / 60 = 0.05 slots per second):

```bash
PREFECT_API_URL=http://127.0.0.1:4200/api \
  uv --directory apps/memory run prefect gcl create voyage-embeddings \
  --limit 3 --slot-decay-per-second 0.05
```

The limit lives on the Prefect server, not in the worker image, so you don't need to rebuild anything.

## 3. Recommended: add a payment method

To run the full backfill, we recommend adding a payment method to your Atlas organization's billing. It will likely cost you nothing: Atlas gives **200 million free tokens per model**, and the full backfill uses about 1.5% of them. Here is the math:

- **Tokens:** 15,276 child chunks × ~200 tokens each (the maximum is 256) ≈ **3M tokens**.
- **Cost past the free tokens:** 3M tokens × $0.06 per million tokens for `voyage-4` ≈ **$0.18** for a full rebuild.

What the payment method buys you is throughput. It moves your key to Tier 1 ([rate limits](https://www.mongodb.com/docs/voyageai/management/rate-limits/)):

| | Requests/minute | Tokens/minute |
| :-- | --: | --: |
| No payment method | 3 | 10K |
| Tier 1 (payment method added) | 2,000 | 8M |

After adding it, switch the YAML back to `voyage_rpm: 2000` and update the limits.

Local Prefect server:

```bash
PREFECT_API_URL=http://127.0.0.1:4200/api \
  uv --directory apps/memory run prefect gcl update voyage-embeddings \
  --limit 2000 --slot-decay-per-second 33.33
```

Prefect Cloud (reads voyage_rpm from the YAML):

```bash
make memory-deploy-prefect-setup-up
```

For reference, with Tier 1 limits and 4 extraction shards on Prefect Cloud, the memory pipeline processed the 10,022 backfill documents in about 8 minutes, embedding 15,276 child chunks. On the free tier, the 10K tokens/minute cap alone would stretch those ~3M tokens over about 5 hours.

**Alternative: host your own embedding model.** If you prefer not to add a payment method, you can serve an open-source embedding model on Modal instead. Modal's free Starter plan includes [$30 of compute every month](https://modal.com/pricing). We cover it in [Deploying embedding models on Modal](03_bonus_deploying_embedding_models_on_modal.md).

## Next steps

To run the memory pipeline, continue with [Running the memory pipeline](02_running_memory_pipeline.md).
