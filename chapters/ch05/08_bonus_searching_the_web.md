# Searching and scraping the web from the CLI

Bonus guide for Chapter 5 on running the MCP server's two web tools, `search_web` and `scrape_web`, from the terminal. They need the Bright Data key and zones from [Offline batch processing](../ch03/01_offline_pipeline.md#running-the-backfill).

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

Neither command stores anything. To add a page to your memory, run the online pipeline on its URL, which ends with `Done. Flow completed successfully.`:

```bash
make memory-run-pipeline MODE=online SOURCE="https://www.mongodb.com/docs/vector-search/"
```
