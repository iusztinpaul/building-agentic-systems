# Resets

Two destructive commands prepare a database for a change that has no migration. The Embedding reset empties one user's vectors after the embedding model changes. The Mode reset drops every user's memory after the Memory mode changes. Both are a dry run until `CONFIRM=yes`. The guides: [`chapters/ch05/03_bonus_modal_embeddings.md`](../../../../chapters/ch05/03_bonus_modal_embeddings.md) and [`chapters/ch09/01_switching_memory_modes.md`](../../../../chapters/ch09/01_switching_memory_modes.md).

## Sub-features

- `reset-embeddings-dry` prints the rows it would empty and writes nothing.
- `reset-embeddings` empties the vectors; the next indexing run embeds the same number of rows.
- `reset-mode-dry` prints the env target, the database and the rows it would drop, and drops nothing.
- `reset-mode` drops `memory` and `memory_clusters` and keeps `documents` and `users`; the next memory run rebuilds everything.

## How to get to it (user POV)

- Run `make memory-reset-embeddings [CONFIRM=yes]` in a terminal.
- Run `make memory-reset-mode [CONFIRM=yes]` in a terminal.

## Driving it with make

Preconditions:

- The [baseline](./README.md#baseline-preconditions), with the stack held: the rebuild steps dispatch flows. The counts below are from the `full` corpus.

- **Embedding dry run.** Run `make memory-reset-embeddings VERIFY=yes`. It prints `Embedding reset: user=<id> database=tree_verify rows=97 (children=97) dry_run=True` and `Nothing written.`, and exits non-zero.
- **Embedding reset.** Run `make memory-reset-embeddings CONFIRM=yes VERIFY=yes`. It prints the same row count with `dry_run=False` and exits 0. A search now logs a `text search:` line and no `vector search:` line.
- **Re-embed.** Run `make memory-run-indexing-pipeline VERIFY=yes`, then `make memory-run-clustering-pipeline VERIFY=yes`. The first logs `indexing: user_id=<id> embedded=97`, the row count of the dry run. The second logs `clustering: … clusters=3 clustered=97 noise=0`. A search logs a `vector search:` line again.
- **Mode dry run.** Run `make memory-reset-mode VERIFY=yes`. It prints `Mode reset — env target: local (mongodb://localhost:27017) · database: tree_verify`, a `→ DROP` line for `memory` and `memory_clusters`, a `→ kept` line for `documents` and `users`, and `Dry run: nothing dropped`. It exits non-zero.
- **Mode reset.** Run `make memory-reset-mode CONFIRM=yes VERIFY=yes`. It prints `Dropped memory (N rows)` and `Dropped memory_clusters (N rows)`, and exits 0.
- **Rebuild.** Run `make memory-run-memory-pipeline VERIFY=yes`. It logs `extraction: user_id=<id> shards=4 succeeded=4 failed=0` and ends `Done. Flow completed successfully.` (57 s on 2026-12-23).
- **Confirm.** Run `make memory-verify REUSE=yes MODULES=memory,storage,retrieval`. It ends `RESULT: PASS`.

## Gotchas

- Read the `database:` field before every `CONFIRM=yes`. Anything but `tree_verify` means `VERIFY=yes` is missing, and the command would drop real data.
- The dry runs exit non-zero by design. Read the output.
- Between a reset and its rebuild, search is degraded or unavailable. Finish the rebuild before any other recipe.
- The Mode reset here rebuilds in the same mode. To verify a mode switch, run `make memory-verify MEMORY_MODE=both`.
- The Mode reset drops the clustering run. Run `make memory-run-clustering-pipeline VERIFY=yes` again before the embedding map.
