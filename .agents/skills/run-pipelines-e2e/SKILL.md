---
name: run-pipelines-e2e
description: "Run the memory pipelines end-to-end (serve workflows, then data → memory → indexing → query) for real-pipeline verification. Use when a feature is done and needs e2e verification before a PR, or when asked to run a pipeline."
---

# Running pipelines & E2E

## 1. Run the verifier — always first

```bash
make memory-verify                              # rag (the YAML default), every default module
make memory-verify MEMORY_MODE=both             # rag, then graphrag — before any PR touching memory
make memory-verify MODULES=data,storage         # only what you touched (the pipeline runs only the phases they need)
make memory-verify REUSE=yes MODULES=retrieval  # dispatch nothing; re-check what tree_verify holds
make memory-verify FROM_DOCUMENTS=yes MODULES=memory  # skip the data phase; start from the stored documents
make memory-verify MODULES=clustering           # opt-in: not in the default set
make memory-verify-scope                        # the modules your branch's diff needs (BASE=origin/main)
```

It ingests the pinned corpus `sources/end_to_end.yaml` into its own `tree_verify` database (user `verify@tree.local`, Opik project `tree-memory-verify`) on a private Prefect server it starts and stops itself, so it never touches `tree`, your serve process or the Docker worker. Exit 0 = `RESULT: PASS`. It prints a per-module table, every FAIL/WARN with its reason, phase latency, query p50 and cost by model; the full record is `apps/memory/.tree/verify/<stamp>-<mode>/report.json` next to the `serve.log`, `mcp.log` and `prefect-server.log` of that run — read those first when a phase fails.

Pick `MODULES` with `make memory-verify-scope`: it maps your diff through the ordered path rules in `verify.scope` (`apps/memory/src/tree/config/default.yaml`). On GitHub, the `e2e` PR label runs the same scope with `MEMORY_MODE=both` (`.github/workflows/e2e.yml`); a PR with no memory-app change verifies nothing. When you add a module or move code, update `verify.scope` in the same commit.

A WARN does not fail the run (latency over budget, no Opik cost). A FAIL on `data: ingested: …` with a `ProxyError: 403` in `serve.log` is the sandbox network, not the code: the host must be allowed in the environment.

## 2. Manual runs — only for what the verifier does not cover

Use the "Paul Iusztin" user. Switching the mode on YOUR database needs a Mode reset first (both modes start from scratch; there is no migration):

```bash
export TREE_MEMORY__MODE=graphrag
make memory-reset-mode                # dry run: env target, host, row counts; exits 1
make memory-reset-mode CONFIRM=yes    # drops `memory` + `memory_clusters` for ALL users; keeps `documents` + `users`
```

Then serve from the working tree (`make memory-serve-workflows &` — the Dockerized `prefect-worker` runs the MAIN checkout baked into its image, so dispatching with only it up tests old code) and run `make memory-run-pipeline` (or `MODE=online SOURCE="<url|path>"`). Read results with `make memory-search QUERY="…"`, `make memory-visualize-structure [QUERY=…]` and, after clustering, `make memory-visualize-embeddings HULLS=true`.

Still manual:

* **The visual surfaces.** `make memory-visualize-structure` (and its MCP twin `visualize_memory_structure`) and `make memory-visualize-embeddings HULLS=true` write HTML only a human can judge. Before the embedding map, run `make memory-run-clustering-pipeline`; on a fresh env its first run spends ~40 s compiling umap's numba kernels, and a corpus below `min_cluster_size` (15) is skipped — export `TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5` in the SERVING shell for a small local corpus.
* **`text_only` degradation.** Drop the vector index and query again: the answer carries `"search_mode": "text_only"` (never an empty list), i.e. degraded shows up as degraded. Restore it right away — leave nothing dropped while you write things up:

  ```bash
  mongosh "mongodb://$MONGO_INITDB_ROOT_USERNAME:$MONGO_INITDB_ROOT_PASSWORD@localhost:$MONGO_PORT/?directConnection=true" \
    --quiet --eval 'db.getSiblingDB("tree").memory.dropSearchIndex("vector_index")'
  make memory-run-indexing-pipeline   # rebuilds it
  ```

  Readiness prints in the `make memory-serve-workflows` terminal, NOT in the streamed flow-run log (a module logger Prefect does not forward; `tasks/132` moves it there). Locally it reads `Vector search index 'vector_index' reports neither 'status' nor 'queryable' (local mongot); treating it as ready`; on Atlas it is `ready (status=READY)`.

* **Session-end hook.** Verify the harness boundary the same way Claude Code does — pipe the `SessionEnd` JSON in (the unit fixture doubles as the payload) and read the receipt line:

  ```bash
  echo '{"session_id":"e2e-1","transcript_path":"tests/unit/mcp/fixtures/session_end_transcript.jsonl","cwd":"'"$PWD"'","hook_event_name":"SessionEnd","reason":"other"}' \
    | uv --directory apps/memory run python scripts/hook_session_end.py tree-memory-local
  ```

  Expect: under 60 s (Claude Code's raised `SessionEnd` budget), one `Ingested session claude-session://e2e-1 duplicate=False flow_run_id=…` line, exit 0. Re-run it for `duplicate=True`. After the run indexes, a phrase from the transcript must come back through `search_memory` / `make memory-search`. Every failure path is a skip + exit 0 by design, so read the LOG, not the exit code.

## 3. Operations with their own procedure

3. **After changing the embedding model (or the Embedding role).** Rows carry no model stamp, so nothing detects a half-migrated database: until you re-embed, stored voyage-3.5 vectors are scored against voyage-4 query vectors and `min_vector_score` may hide everything. Run the **Embedding reset** once per user, then the two phases that refill it:

   ```bash
   make memory-reset-embeddings                      # DRY RUN — prints the row count it would empty
   make memory-reset-embeddings CONFIRM=yes          # empties child-chunk + entity vectors, clears cluster_id/viz
   make memory-run-indexing-pipeline                 # re-embeds with the CURRENT models.search_embedding
   make memory-run-clustering-pipeline               # re-maps; without it the embedding map stays stale
   ```

   Without `CONFIRM=yes` it changes nothing — that is the dry run, and the count it prints is what `Embedded N nodes` must match afterwards. It is idempotent and per user (`USER_IDENTIFIER=` / `USER_ID=`). Between the reset and the indexing run, search runs on the text leg only.

4. **Models on Modal.** One target family serves both kinds — embedding models and LLMs — and takes the Hugging Face `repo_id` of a **Modal catalog** entry (`modal.embedding_models` / `modal.llm_models` in `apps/memory/src/tree/config/default.yaml`):

   ```bash
   make memory-deploy-model MODEL=Qwen/Qwen3-Embedding-0.6B    # deploy
   make memory-deploy-model-test MODEL=Qwen/Qwen3-Embedding-0.6B  # smoke test
   make memory-deploy-model-stop MODEL=Qwen/Qwen3-Embedding-0.6B  # stop — ALWAYS, a GPU bills while it is up
   ```

   You never pick how it is served. The driver asks Modal first and logs ONE `Routing …` line that records the decision and its reason — `Routing Qwen/Qwen3-Embedding-0.6B: Modal accepted it → Dedicated endpoint tree-qwen3-embedding-0-6b`, or `Routing voyageai/voyage-4-nano: not in Modal's endpoint catalog, no catalog base → vLLM App`. That line and `modal endpoint list` / `modal app list` are the only record of the route; no file holds it. `SERVING=endpoint|app` pins one path for ONE command — an ops escape hatch, never configuration. The smoke test is path-blind too, and the entry's kind picks it: vectors and a ranking for an embedding model, one JSON-mode chat completion for an LLM, a 401 without the Proxy token on both.

   `HF_TOKEN` in `.env` is needed ONLY for a private or gated Hugging Face repo; empty (the default) changes no command. Every name this project creates starts with `tree-` (the app is `ep-tree-<slug>`), a deploy refuses a name that is already live, and a stop is only ever issued for a prefixed name — so an endpoint you made by hand in the dashboard is never touched.

   A cold start is waited out, not failed on: a scaled-to-zero server answers `/health` with 503 in about a second, and the poller keeps going (`Still cold (HTTP 503) at … — 55s/600s`) until `Warm: … answered HTTP 200 after 104s`. For a slow first boot — a big model downloading its weights — raise the budget for that one command with `TREE_MODAL__WARMUP_DEADLINE_S=1200`. A **Dedicated endpoint** additionally reports `provisioning` in `modal endpoint list --json` for a few minutes after `create` returns; `-test` waits that out itself (`Provisioning: … — 120s/1800s`) before it polls `/health`.

   To see what a `make memory-deploy-model*` target would run WITHOUT deploying, add `DRY_RUN=yes`: it logs the redacted `modal` command and exits 0 without starting `modal`. That is the only safe way — a fake `modal` on `PATH` does NOT work under `make` / `uv run`, because `.venv/bin` comes first and the real CLI runs (on 2026-09-20 this deployed over a live endpoint).

5. **Clean up.** Stop the serve process and any MCP server you started, stop every Modal model you deployed, and remove stray artefacts (`.tree/graphs/*.html`) so the worktree stays clean.
