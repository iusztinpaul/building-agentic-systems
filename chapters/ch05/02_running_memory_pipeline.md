# Running the memory pipeline

Guide on running the memory pipeline end-to-end, from Chapter 5, section `5.2` of the book. It assumes your Voyage key and rate limits are set, as shown in [Setting up the memory pipeline](01_setup_memory_pipeline.md).

## 1. A light run

Run the whole pipeline (data → ingestion → indexing) over the light sources (the ~10 Substack articles from Chapter 2). It works on a free key too:

```bash
make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com   # skip if you signed up in Chapter 2; use YOUR OWN email
make memory-run-pipeline SOURCE_FILE="sources/light.yaml"
```

On a free key, expect it to be slow. Voyage will answer some requests with `429 Too Many Requests`, the HTTP error for going over the rate limit. The pipeline waits and retries automatically, so a `429` in the logs is not a failure.

## 2. Running the full offline pipeline

We recommend [adding a payment method](01_setup_memory_pipeline.md#3-recommended-add-a-payment-method) before the full run.

First, let's build the intuition by running the two phases one at a time. Process the documents from the warehouse into the memory:

```bash
make memory-run-memory-pipeline
```

Then index them:

```bash
make memory-run-indexing-pipeline
```

To process only specific documents, pass their ids: `make memory-run-memory-pipeline DOC_IDS="<id>[,<id2>]"`.

Or run the whole offline pipeline end-to-end (data -> ingestion -> indexing) over the backfill sources:

```bash
make memory-run-pipeline SOURCE_FILE="sources/backfill.yaml"
```

The Make command triggers the same coordinator-worker pattern implemented with Prefect that we explained in detail in Chapter 2. Each shard processes N documents independently in parallel (`extraction.num_shards` in the YAML). This time the logic is ten times simpler, as each source is normalized to the same document structure. Thus, we have only one unified workflow.

Optionally, run it over the listen sources too (the RSS feeds the nightly cron polls):

```bash
make memory-run-pipeline SOURCE_FILE="sources/listen.yaml"
```

Once the nightly schedule is on, you don't have to run `listen.yaml` by hand: the scheduled offline pipeline loads it every night at 3 AM UTC and carries it through ingestion, indexing, and clustering. The repository ships with that schedule **paused**, so it never runs (or spends tokens) until you opt in. To turn it on, set `prefect.offline_cron_active: true` in [apps/memory/src/tree/config/default.yaml](../../apps/memory/src/tree/config/default.yaml) and deploy again (a push to `main`, or `make memory-deploy-prefect-setup-up`).

To confirm the memory landed, run `make memory-check-db`.

## 3. Visualizing the memory

The best way to see the results of the ingestion is by visualizing all the clustered embeddings projected into a 2D space. First, we need to cluster the data:

```bash
make memory-run-clustering-pipeline
```

Next, to visualize it:

```bash
make memory-visualize-embeddings
```

This will pop up an interactive visualization in your browser, like the one in Figure 5.8:

![Figure 5.8 The embedding space after the offline run. Every dot is a child chunk. Every color is a cluster, while gray is noise.](assets/5_2_1_embedding_space.png)

Once you run the clustering pipeline, all the clusters are cached within MongoDB. Plus, once you turn on the nightly schedule (`prefect.offline_cron_active: true`), the scheduled offline pipeline recomputes them each night automatically. Note that you can view the embeddings without clustering them, but this makes looking at them so much easier!

The map only reads the latest clustering run, so chunks ingested after it are left off until the next one. Also, clustering is skipped when you have fewer than 15 embedded chunks (`memory.clustering.hdbscan.min_cluster_size`).

To see how the memory is organized instead (each document, its parent chunks, and their child chunks), render the structure view.

```bash
make memory-visualize-structure
```

Add `QUERY` to narrow it to the results of a search:

```bash
make memory-visualize-structure QUERY="How does memory for AI agents work?"
```

![The structure view narrowed to the query "How does memory for AI agents work?": the matching documents, their parent chunks, and the child chunks that hit.](assets/5_2_1_memory_structure.png)

## 4. Querying the memory

To search the memory from the CLI, which prints the ranked parent chunks as text:

```bash
make memory-search QUERY="AI agents"
```

It prints one block per parent chunk, best match first:

```
[<score>] <document title> — <heading> > <subheading>
    <the first 300 characters of the parent chunk>
    matched children: <number of child chunks that matched>
```

The score comes from fusing the vector and text rankings, so it only orders the results. Even the best match scores around `0.03`.

## Next steps

To host your own embedding model, continue with [Deploying embedding models on Modal](03_bonus_deploying_embedding_models_on_modal.md). To run the pipeline in the cloud, skip to [Deploying the memory pipeline to Prefect Cloud](04_deploy_memory_pipeline_to_prefect_cloud.md).
