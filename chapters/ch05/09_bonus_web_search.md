# Searching and scraping the web from the CLI

This bonus guide runs the MCP server's two web tools, `search_web` and `scrape_web`, from the terminal. They need the Bright Data key and zones from [Offline batch processing](../ch03/01_offline_pipeline.md#running-the-backfill).

Search the web:

```bash
make memory-search-web QUERY="MongoDB Atlas vector search" NUM_RESULTS=5
```

Expected output, followed by the same results as JSON:

```text
Got 5 result(s) for query='MongoDB Atlas vector search':
[1] MongoDB Vector Search — https://www.mongodb.com/products/platform/atlas-vector-search
```

Scrape specific pages:

```bash
make memory-scrape-web URLS="https://example.com,https://www.iana.org/help/example-domains"
```

Expected outcome: a JSON with one entry per page, each with `"success": true` and the page's text under `content`.

By default, neither command stores anything. To store the top results of a search as documents, add `INGEST=true`, and set how many with `INGEST_TOP_K`:

```bash
make memory-search-web QUERY="MongoDB Atlas vector search" INGEST=true INGEST_TOP_K=2
```

Expected output, before the JSON:

```text
Submitted the web ingest run: flow_run_id=<flow-run-id> urls=2
```

After the run completes in the Prefect dashboard, make the pages searchable:

```bash
make memory-run-memory-pipeline
```

To add a single page to your memory in one step, run the online pipeline on its URL. It ends with `Done. Flow completed successfully.`:

```bash
make memory-run-pipeline MODE=online SOURCE="https://www.mongodb.com/docs/vector-search/"
```

## Next steps

To run the harness, continue with [Chapter 6](../ch06/README.md).
