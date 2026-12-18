# Offline batch processing: backfills and crons

The guide for running the data pipeline in offline batch mode, from Chapter 3, section `3.1.2 Offline batch processing: backfills and crons` of the book. It assumes the local stack and the user from [Base setup](../../setup/README.md).

The offline pipeline runs in two modes: a backfill, which you trigger once by hand, and a cron job, which runs every night at 3 AM UTC. The cron ships paused. To turn it on, set `prefect.offline_cron_active: true` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml) and rebuild the worker, as shown in [The local stack](../../setup/02_the_local_stack.md#rebuilding-the-worker).

![The two offline sub-modes. A backfill runs once over historical data; scheduled batch processing re-runs on a cron over sources that keep changing.](assets/2_3_2_offline_sub_modes.png)

## Running the backfill

Web links and YouTube videos go through [Bright Data](https://brightdata.com/). Under **Web Access → Create API**, create a Web Unlocker zone named `tree_unlocker` and a SERP zone named `tree_serp`:

![Creating the `tree_unlocker` Web Unlocker zone](assets/2_3_2_brightdata_unlocker.png)

![Creating the `tree_serp` SERP zone](assets/2_3_2_brightdata_serp.png)

Add them to `.env`:

```bash
BRIGHTDATA_API_KEY=your-brightdata-api-key
BRIGHTDATA_UNLOCKER_ZONE=tree_unlocker
BRIGHTDATA_SERP_ZONE=tree_serp
```

Recreate the containers, so the worker picks them up. `docker ps` must list all four `tree-*` containers again:

```bash
make local-restart
```

Run the backfill over `sources/backfill.yaml`, which takes 1 to 2 minutes:

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/backfill.yaml"
```

Expected output, at the end of the logs:

```text
data: shards=5 succeeded=5 failed=0 items_failed=0
Done. Flow completed successfully.
```

The run executes on Prefect's worker, so it continues even if you close the terminal. This is how it looks in the Prefect dashboard:

![The backfill in the Prefect UI. One `data-etl-coordinator` run dispatches five `data-etl-worker` runs](assets/2_3_2_prefect_backfill.png)

## The ingested data

Check the documents:

```bash
make memory-check-db
```

Expected output, after running only the backfill:

```text
tree.documents: 10226 docs
```

| Source type | Documents |
| :-- | --: |
| Hugging Face arXiv papers | 10,000 |
| Substack articles | 10 |
| Web | 9 |
| YouTube videos | 3 |
| Latent (references found within the articles) | 204 |
| **Total** | **10,226** |

## Ingesting your own sources

You can ingest ad-hoc sources without touching the YAML files. Each command ends with `Done. Flow completed successfully.`

One or more URLs, separated by spaces, through the offline pipeline:

```bash
make memory-run-data-pipeline URI="https://www.anthropic.com/engineering/writing-tools-for-agents"
```

One URL, through the online pipeline:

```bash
make memory-run-data-pipeline MODE=online SOURCE="https://www.anthropic.com/engineering/building-effective-agents"
```

If the URL is already in the database, the online pipeline prints `Already ingested: <url>` and runs nothing.

One local file, through the online pipeline. A relative path resolves against the repository root:

```bash
make memory-run-data-pipeline MODE=online SOURCE="data/notes/rdf-vs-labeled-property-graphs.md" TITLE="My notes"
```

## Next steps

To deploy the database to the cloud, continue with [Deploying MongoDB](02_optional_deploying_mongodb.md). To stay local, skip to [Chapter 4](../ch04/README.md).
