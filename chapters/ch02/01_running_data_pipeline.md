# Running the data pipeline

The guide for Chapter 2, section `2.2 Run it first` of the book. It assumes the local stack from [Local setup](../../setup/README.md) is up.

Before going through the code, let's run the whole data pipeline once to build up the intuition. `sources/light.yaml` is a light config containing only ~10 Substack articles, with plain GET requests, no API keys, so the first run needs nothing beyond a simple Docker setup.

Run all the commands from the repository root.

Point the environment to the local Docker infrastructure:

```bash
make env-local
```

Start it. This brings up MongoDB, the Prefect server, and a worker that serves all the pipelines:

```bash
make local-start
```

Create your user, as every document belongs to one. Use **your own email**:

```bash
make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com
```

Run the pipeline:

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
```

We kick off the offline pipeline that runs the coordinator, which groups the ten Substack articles from `sources/light.yaml` into one shard running on one worker that ingests all of them as `Document` instances into the `documents` MongoDB collection.

Within Prefect's dashboard, Runs tab, accessible at http://127.0.0.1:4200/dashboard, as shown in Figure 2.10, you can clearly see the order in which the flow runs are executed (bottom to top). The offline pipeline, coordinator, and worker deployments are generic layers that dispatch to whichever specialized ETL each shard needs. In this case, only the Substack ETL. If, among the sources, we had a YouTube link, we would have two specialized ETLs on top of the coordinator and worker: Substack and YouTube.

![Figure 2.10 The quick-start run in Prefect's dashboard](assets/2_2_1_prefect_dashboard.png)

On the database side, for a quick check, you can run `make memory-check-db`, which checks your connectivity and lists the number of documents in all your collections, such as `tree.documents: 214 docs`. Having 214 documents, instead of 10, makes sense because of the latent type ingesting references found within the Substack articles.

Still, for future steps, we recommend using either their [mongosh CLI](https://www.mongodb.com/try/download/shell) coupled with a coding agent like Claude Code or Codex or their [MongoDB Compass GUI](https://www.mongodb.com/try/download/compass) when manually inspecting the data. You can connect to the database using this connection string:

```
mongodb://tree:tree@localhost:27017/?directConnection=true&authSource=admin
```

## Next steps

To run the backfill, continue with [Offline batch processing: backfills and crons](../ch03/01_offline_pipeline.md).
