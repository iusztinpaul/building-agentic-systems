# Offline batch processing: backfills and crons

This is the guide used to run the data pipeline in offline batch mode, from Chapter 3, section `3.1.2 Offline batch processing: backfills and crons` of the book.

In our data layer, we will need both offline modes: backfill and cron jobs. The backfill mode, which will be run once "manually" by an engineer or an agent via the CLI. The cron jobs will be configured to run each night at 3 AM UTC via Prefect's scheduled jobs. The repository ships with this schedule paused; set `prefect.offline_cron_active: true` in [apps/memory/src/tree/config/default.yaml](../../apps/memory/src/tree/config/default.yaml) and deploy again to turn it on.

![The two offline sub-modes. A backfill runs once over historical data; scheduled batch processing re-runs on a cron over sources that keep changing.](assets/2_3_2_offline_sub_modes.png)

## Running the backfill

Custom web links from LinkedIn, X, Reddit, blogs and YouTube go through Bright Data, so first set `BRIGHTDATA_API_KEY`, `BRIGHTDATA_UNLOCKER_ZONE`, and `BRIGHTDATA_SERP_ZONE` in `.env` (create a Web Unlocker zone named `tree_unlocker` and a SERP zone named `tree_serp` under **Web Access → Create API**), then recreate the worker so it picks them up with `make local-restart`.

Web Unlocker:
![Creating the `tree_unlocker` Web Unlocker zone](assets/2_3_2_brightdata_unlocker.png)

SERP zone:
![Creating the `tree_serp` SERP zone](assets/2_3_2_brightdata_serp.png)

To manually trigger the backfill for the sources defined in `sources/backfill.yaml`, we must run the command below, which spins up the Prefect flow runs, the coordinator, the workers, and the ETLs. That will ingest Substack articles, YouTube videos, arXiv papers, and custom web links from all the hardcoded URLs defined in the YAML file.

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/backfill.yaml"
```

Note that the run executes on Prefect's workers (even when running locally). Thus, you can even close the terminal, and the ingestion won't stop. Open the local Prefect dashboard to see the flow runs in action. You can easily point to a new source just by changing the `SOURCE_FILE`.

You can also ingest ad-hoc URLs without touching the YAML files, either as a batch or one source on demand:

One or more URLs, separated by spaces. You can combine them with `SOURCE_FILE`:

```bash
make memory-run-data-pipeline URI="https://news.site/post"
```

One URL, through the online pipeline:

```bash
make memory-run-data-pipeline MODE=online SOURCE="https://example.com/some-post"
```

One local file:

```bash
make memory-run-data-pipeline MODE=online SOURCE="/path/to/notes.md" TITLE="My notes"
```

The backfill looks like this in Prefect:

![The backfill in the Prefect UI. One `data-etl-coordinator` run dispatches five `data-etl-worker` runs](assets/2_3_2_prefect_backfill.png)

## The ingested data

After running only the backfill job, the table below shows the distribution of our ingested data. As we ingested only the abstracts from the arXiv papers, we have only ~200 latent documents.

| Source Type | Documents |
| :-- | --: |
| Hugging Face arXiv papers | 10,000 |
| Substack articles | 10 |
| Web | 9 |
| Youtube Videos | 3 |
| **Ingested from the backfill** | **10,022** |
| latent | 204 |
| **Total in `documents`** | **10,226** |

## Next steps

To deploy the database, continue with [Deploying MongoDB](02_deploying_mongodb.md).
