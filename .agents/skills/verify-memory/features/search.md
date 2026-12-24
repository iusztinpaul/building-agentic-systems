# Search memory

Search answers a question with the parent chunks that match it, best first, each with its document and the child chunks that made it rank. It says when nothing matches, and when one of its two searches (vector, text) was unavailable.

## Sub-features

- `search-ranked` returns the expected document in the top 3 for a query the corpus answers.
- `search-empty` answers `nothing_found` for an off-topic query instead of unrelated passages.
- `search-degraded` keeps answering on one search when the other is unavailable, and says so.

## How to get to it (user POV)

- Run `make memory-search QUERY="…" [TOP_K=N]` in a terminal.
- Call the MCP tool `search_memory` from an agent.

## Driving it with make

Preconditions:

- The [baseline](./README.md#baseline-preconditions).

- **Ranked answers.** Run the golden queries. Run `make memory-verify REUSE=yes MODULES=retrieval`. The report shows one `retrieval: golden: <query> — rank 1 (need ≤ 3), outcome found` line, a SKIP for each golden query that only the `full` corpus answers, and `retrieval: search_mode hybrid`.
- **CLI answer.** Ask one question. Run `make memory-search QUERY="semantic, episodic and procedural memory for AI agents" TOP_K=2 VERIFY=yes`. The log has a `vector search:` and a `text search:` line, and the first block is `[0.033] How Does Memory for AI Agents Work?`.
- **MCP answer.** Ask through the tool. Run `uv --directory apps/memory run fastmcp call .tree/verify/.mcp.json search_memory query="semantic, episodic and procedural memory for AI agents" top_k=1 --auth none`. The JSON has `"outcome": "found"`, `"search_mode": "hybrid"` and one parent whose `parent_id` ends in `how-does-memory-for-ai-agents-work:p0`.
- **Nothing found.** Ask nonsense. Run `make memory-search QUERY="zzzq wamble frobnitz" VERIFY=yes`. It logs `No child hits for query (outcome=nothing_found, search_mode=hybrid)` and prints `No results.`.
- **Degrade.** Drop the vector index, then ask again. Run `mongosh "mongodb://$MONGO_INITDB_ROOT_USERNAME:$MONGO_INITDB_ROOT_PASSWORD@localhost:$MONGO_PORT/?directConnection=true" --quiet --eval 'db.getSiblingDB("tree_verify").memory.dropSearchIndex("vector_index")'` and the CLI search above. It prints `Search unavailable: search index 'vector_index' absent; the query runs text_only` and `Search ran text_only — the other search was unavailable; results may miss matches.`, and still returns the block.
- **Restore.** Rebuild the index right away. Run `make memory-run-indexing-pipeline VERIFY=yes`, then the CLI search. It ends `Done. Flow completed successfully.` and the search logs a `vector search:` line again.

## Gotchas

- Restore the index before anything else. A later `REUSE=yes` run fails `storage: vector_index exists` otherwise.
- The `mongosh` line reads the credentials from your shell. Load them first with `set -a; . ./.env; set +a`.
- With both indexes gone, `make memory-search` exits non-zero with `vector and text search are both unavailable — retryable`. This happens right after a Mode reset.
- A score near `0.016` instead of `0.033` means one search ranked the hit, not two.
