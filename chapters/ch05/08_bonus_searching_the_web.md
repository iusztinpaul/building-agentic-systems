# Searching and scraping the web from the CLI

Bonus guide for Chapter 5 on running the MCP server's two web tools, `search_web` and `scrape_web`, from the terminal.

They need `BRIGHTDATA_API_KEY`, plus `BRIGHTDATA_SERP_ZONE` for search and `BRIGHTDATA_UNLOCKER_ZONE` for scraping. [Offline batch processing](../ch03/01_offline_pipeline.md#running-the-backfill) shows how to create both zones.

Search the web:

```bash
make memory-search-web QUERY="MongoDB Atlas vector search" NUM_RESULTS=5
```

Search the web and store the top 2 pages as documents:

```bash
make memory-search-web QUERY="MongoDB Atlas vector search" INGEST=true INGEST_TOP_K=2
```

Stored pages become searchable only after you run `make memory-run-memory-pipeline` and `make memory-run-indexing-pipeline`.

Scrape specific pages, without storing them:

```bash
make memory-scrape-web URLS="https://example.com,https://www.iana.org/help/example-domains"
```
