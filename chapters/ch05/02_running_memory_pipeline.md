# Running the memory pipeline

The guide for running the memory pipeline end-to-end, from Chapter 5, section `5.2` of the book. It assumes your Voyage key and rate limits are set, as shown in [Setting up the memory pipeline](01_setup_memory_pipeline.md). For how long each run takes on your key, see [How far the Voyage free tier takes you](../../README.md#how-far-the-voyage-free-tier-takes-you).

> **Note:** Duplicates are not ingested again. If you already ran the light run or the full backfill, the pipeline skips what is already in and processes only the rest. Thus, if you ran the Chapter 3 backfill but not the memory pipeline, the first run embeds all of its ~10,000 documents, which takes about 10 minutes on Tier 1.

## 1. A light run

Run the whole pipeline (data → ingestion → indexing) over the 10 Substack articles from Chapter 2:

```bash
make memory-run-pipeline SOURCE_FILE="sources/light.yaml"
```

Expected output, at the end of the logs, after about 1 minute on Tier 1:

```text
data: shards=1 succeeded=1 failed=0 items_failed=0
extraction: user_id=<user-id> shards=4 succeeded=4 failed=0
indexing: user_id=<user-id> embedded=0
Done. Flow completed successfully.
```

`embedded=0` is expected: the ingestion already embedded the chunks, and indexing only fills in the missing ones. On a free key, the run takes longer, and the logs show `429 Too Many Requests` errors, which the pipeline retries by itself.

## 2. Running the full offline pipeline

We recommend [adding a payment method](01_setup_memory_pipeline.md#3-recommended-add-a-payment-method) first. On Tier 1, the full run takes about 10 minutes:

```bash
make memory-run-pipeline SOURCE_FILE="sources/backfill.yaml"
```

Expected output, at the end of the logs:

```text
data: shards=5 succeeded=5 failed=0 items_failed=0
extraction: user_id=<user-id> shards=4 succeeded=4 failed=0
indexing: user_id=<user-id> embedded=0
Done. Flow completed successfully.
```

Check that the memory landed:

```bash
make memory-check-db
```

Expected output, where `tree.memory` holds the documents, the parent chunks, and the child chunks:

```text
tree.documents: 10230 docs
tree.memory: 35371 docs
```

Your numbers will differ a little, depending on what you ingested.

You can also run the two memory phases one at a time. They skip what is already done, so now both finish in seconds, with `shards=0` and `embedded=0`.

Process the pending documents into the memory:

```bash
make memory-run-memory-pipeline
```

To process only specific documents, add their ids, as in `DOC_IDS="<id>,<id2>"`.

Embed the chunks that miss a vector:

```bash
make memory-run-indexing-pipeline
```

Optionally, ingest the RSS feeds from `sources/listen.yaml`, the ones the nightly schedule polls once you [turn it on](../ch03/01_offline_pipeline.md). It ends with `Done. Flow completed successfully.`:

```bash
make memory-run-pipeline SOURCE_FILE="sources/listen.yaml"
```

The pipeline splits the pending documents into 4 shards, processed in parallel. To change it, set `extraction.num_shards` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) and [rebuild the worker](../../setup/02_the_local_stack.md#rebuilding-the-worker).

## 3. Visualizing the memory

Cluster the embeddings, which takes 2 to 3 minutes:

```bash
make memory-run-clustering-pipeline
```

Expected output, at the end of the logs:

```text
clustering: user_id=<user-id> run_id=eb56168d-... clusters=189 clustered=9181 noise=6128
Done. Flow completed successfully.
```

Open the embedding map in your browser:

```bash
make memory-visualize-embeddings
```

![Figure 5.8 The embedding space after the offline run. Every dot is a child chunk. Every color is a cluster, while gray is noise.](assets/5_2_1_embedding_space.png)

The map shows only the chunks from the latest clustering run, so run the clustering again after you ingest more. It needs at least 15 chunks.

Open the structure of the memory, which links each document to its parent and child chunks:

```bash
make memory-visualize-structure
```

Narrow it to the results of a search:

```bash
make memory-visualize-structure QUERY="How does memory for AI agents work?"
```

![The structure view narrowed to the query "How does memory for AI agents work?": the matching documents, their parent chunks, and the child chunks that hit.](assets/5_2_1_memory_structure.png)

Each command also prints the path of the HTML file it opens, such as `Wrote .../apps/memory/.tree/graphs/structure-20261214-205718.html`.

## 4. Querying the memory

Search the memory from the CLI:

```bash
make memory-search QUERY="AI agents"
```

Expected output, with one block per parent chunk, best match first:

```text
[0.029] Generative to Agentic AI: Survey, Conceptualization, and Challenges
    Agentic AI builds upon Generative AI (GenAI). It constitutes the next major step in the evolution of AI ...
    matched children: 2
```

The score only orders the results. Even the best match scores around `0.03`. If you get `Search unavailable` right after restarting the local stack, the search engine is still syncing, so try again in a minute.

## Next steps

To host your own embedding model, continue with [Deploying embedding models on Modal](03_bonus_modal_embeddings.md). To run the pipeline in the cloud, skip to [Deploying the memory pipeline to Prefect Cloud](05_optional_deploying_memory.md). To stay local, skip to [Running the MCP server](07_running_mcp_server.md).
