# Running the data pipeline

This guide follows section `2.2 Run it first` of the book. It assumes you went through [Base setup](../../setup/README.md).

Check that the local stack and your user are in place. Every line must print `[OK]`:

```bash
make check-setup
```

Run the pipeline over the 10 Substack articles from `sources/light.yaml`. It takes about 1 minute and needs no API keys:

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

The other 204 documents are `latent`: the references found within the articles.

To see the order in which the flows ran, from bottom to top, open the **Runs** tab from http://127.0.0.1:4200/dashboard:

![Figure 2.10 The quick-start run in Prefect's dashboard](assets/2_2_1_prefect_dashboard.png)

To look at the documents themselves, connect mongosh or MongoDB Compass as shown in [Optional tools](../../setup/03_optional_tools.md#browsing-the-database).

## Next steps

To run the backfill, continue with [Chapter 3](../ch03/README.md).
