# Running the data pipeline

The guide for Chapter 2, section `2.2 Run it first` of the book. It assumes you went through [Base setup](../../setup/README.md).

Let's run the whole data pipeline once, to build up the intuition before going through the code. `sources/light.yaml` contains 10 Substack articles and needs no API keys.

Point the environment to the local Docker stack, which prints `Env target: local (.env)`:

```bash
make env-local
```

Start it, if it's not already running. `docker ps` must list four `tree-*` containers:

```bash
make local-start
```

Create your user, if you haven't during the base setup. Use **your own email**. It prints `Set current user -> id=<user-id>`:

```bash
make memory-signup USER_IDENTIFIER=pauliusztin@decodingai.com
```

Run the pipeline, which takes about 1 minute:

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
```

Expected output, at the end of the logs:

```text
data: shards=1 succeeded=1 failed=0 items_failed=0
Done. Flow completed successfully.
```

Check what landed in the database:

```bash
make memory-check-db
```

Expected output, among the other collections:

```text
tree.documents: 214 docs
```

You get 214 documents instead of 10 because the pipeline also stores the references found within the articles, as `latent` documents.

To see the order in which the flows ran (bottom to top), open the **Runs** tab from http://127.0.0.1:4200/dashboard:

![Figure 2.10 The quick-start run in Prefect's dashboard](assets/2_2_1_prefect_dashboard.png)

To look at the documents themselves, connect mongosh or MongoDB Compass as shown in [Optional tools](../../setup/03_optional_tools.md#browsing-the-database).

## Next steps

To run the backfill, continue with [Offline batch processing: backfills and crons](../ch03/01_offline_pipeline.md).
