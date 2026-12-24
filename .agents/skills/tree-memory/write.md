# Tree Memory: write chains

Report the receipt of each ingest as it is. It carries no counts.

## Write → Write

1. **Ingest directly, without searching first.** Each ingest tool deduplicates on `source_uri`. The exception is `ingest_conversation` with a known `session_uri` and a changed text, which replaces the stored version.
   - Good: `ingest_url(url)` → `duplicate: true` → "Already in memory as `<source_uri>`."
   - Bad: `search_memory(<page title>)` first, then `ingest_url` anyway.
2. **For many sources, make one ingest call per source, in parallel,** so every source gets its own receipt.
3. **To save web pages, chain `search_web` → `scrape_web` → `ingest_url` on each page the user keeps.** `search_web(ingest=true)` only stores the raw pages, with no receipt per URL. They stay unsearchable until `make memory-run-memory-pipeline` runs. Use it only for a bulk queue that the user agrees can wait.
   - Good: "keep the top two" → `ingest_url` × 2 → two receipts reported.
   - Bad: `search_web(..., ingest=true)`, then telling the user the pages are in memory.
4. **For a local file, `Read` it yourself, then call `ingest_file` with its absolute path and text.**
5. **For "remember this" mid-session, call `ingest_conversation` with the relevant exchange.** The SessionEnd hook already saves whole sessions.

## Write → Read

1. **After `duplicate: false`, report `source_uri` and `flow_run_id`.** An empty search right after means "not written yet".
2. **Every ingest makes the embedding map stale** until the nightly offline pipeline or `make memory-run-clustering-pipeline` runs. Say so when the user asks for the map after adding content.
3. **`duplicate: true` but search finds nothing means that an earlier run stored the source and failed to process it.** Ingesting again skips the processing. Offer `make memory-run-memory-pipeline MODE=online SOURCE_URIS=<source_uri>`.
   - Good: "It's stored but was never indexed. `make memory-run-memory-pipeline MODE=online SOURCE_URIS=https://…` will finish it."
   - Bad: calling `ingest_url` again.
4. **In graphrag, after several ingests, offer the duplicate review loop** in [`graphrag.md`](graphrag.md).
