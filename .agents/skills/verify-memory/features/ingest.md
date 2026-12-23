# Ingest sources

Ingest turns a source (a Substack article or feed, a YouTube video or channel feed, a web page, an X post, a local file, a Hugging Face dataset, a conversation) into searchable documents. Each document is one row in `documents`, its parent and child chunks in `memory`, and in `graphrag` its entities and edges.

## Sub-features

- `ingest-offline` ingests a whole source file in one offline run: data, extraction, indexing.
- `ingest-online` ingests one source and makes it searchable in the same run.
- `ingest-mcp` ingests through the MCP tools and answers with a receipt.
- `ingest-duplicate` answers `duplicate: true` for a source the memory already holds and starts no run.
- `ingest-idempotent` leaves the row counts unchanged when a phase runs twice.

## How to get to it (user POV)

- Run `make memory-run-pipeline` for the offline run, with `SOURCE_FILE="…"` or `URI="…"` to pick the sources.
- Run `make memory-run-pipeline MODE=online SOURCE="<url|path>"` for one source.
- Run one phase alone: `make memory-run-data-pipeline`, `make memory-run-memory-pipeline`, `make memory-run-indexing-pipeline`.
- Run `make memory-search-web QUERY="…" INGEST=true` to store the pages of a web search.
- Call the MCP tools `ingest_url`, `ingest_file` or `ingest_conversation` from an agent.
- Wait for the nightly offline run of the served workflows.

## Driving it with make

Preconditions:

- The [baseline](./README.md#baseline-preconditions). A run without `REUSE=yes` covers `ingest-offline`, `ingest-duplicate` and `ingest-idempotent` by itself.

- **Offline run.** Ingest the pinned corpus. Run `make memory-verify MODULES=data,memory,storage,orchestration`. The report shows `data: every corpus entry ingested — 12/12 document(s)`, one `data: ingested: …` line per corpus entry, one `memory: tree: <title> — N parents, M children` line per document, `storage: indexing idempotent — embedded rows N -> N` and `orchestration: no failed runs`.
- **One source online.** Write a note and ingest it. Run `printf '# Amber kestrel rollout\n\nThe amber kestrel rollout ships the hold mode to every contributor.\n' > <run>/manual/amber-kestrel.md` and `make memory-run-pipeline MODE=online SOURCE=<run>/manual/amber-kestrel.md VERIFY=yes`. It prints `Submitted flow run <id>` and ends with `Done. Flow completed successfully.` (23 s on 2026-12-23).
- **Read it back.** Search for the note. Run `make memory-search QUERY="amber kestrel rollout" TOP_K=1 VERIFY=yes`. The first block is `[0.033] amber-kestrel.md — Amber kestrel rollout` with `matched children: 1`.
- **MCP receipt.** Ingest the same note through the MCP tool. Run `uv --directory apps/memory run fastmcp call .tree/verify/.mcp.json ingest_file file_path=<run>/manual/amber-kestrel.md content="# Amber kestrel rollout" title="Amber kestrel rollout" --auth none`. The receipt carries `"duplicate": true`, `"status": "duplicate"` and `"flow_run_id": null`.
- **MCP URL.** Ingest a page the memory does not hold. Run `uv --directory apps/memory run fastmcp call .tree/verify/.mcp.json ingest_url url=https://www.anthropic.com/engineering/building-effective-agents --auth none`. The receipt carries `"duplicate": false`, `"status": "scheduled"` and a `flow_run_id`. Repeat the call 30 s later: it answers `"duplicate": true`.

## Gotchas

- A document you add by hand makes the next `REUSE=yes` run report `FAIL data: no unexpected documents`. That check is right: run without `REUSE=yes` for a clean verdict, or pass `MODULES` without `data`.
- The Docker `prefect-worker` runs the code copied into its image ([Rebuilding the worker](../../../../setup/02_the_local_stack.md#rebuilding-the-worker)). Dispatching without `VERIFY=yes` tests old code.
- Each feed entry stores only its newest item (`max_items: 1`), so that document changes when the author publishes. Good: a golden query on the pinned article. Bad: a golden query on the feed's item.
- `FAIL data: ingested: web https://x.com/… — content 170 readable chars` means the web pipeline stored the login wall of the X post, not the post (2 of 3 runs on 2026-12-23). Its golden query fails with it. Both are a defect in web ingestion: report them, and do not drop the entry.
- A `FAIL data: ingested: …` with `ProxyError: 403` in `<run>/serve.log` means the sandbox blocks that source's host. Report it as blocked; do not edit the corpus.
- The receipt of an ingest tool comes back before the run finishes. Wait for the run, then search.
- `make memory-search-web INGEST=true` and the nightly run have no recipe here. Report them unverified when your change touches them.
