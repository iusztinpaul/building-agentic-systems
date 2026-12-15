---
id: 202-memory-verify
status: done
feature: memory-verify
---

# `make memory-verify`: a module-siloed, end-to-end verifier for the memory app over a pinned corpus

Tags: `verification`, `e2e`, `memory`, `prefect`, `mongodb`, `mcp`, `observability`
Depends on: —
Blocks: —
Implements: amends ADR-003 (a `local_file` source variant — Status-line note, body untouched)
Scope: `apps/memory` only. The harness (`apps/harness`) and its session-end hook boundary are out of scope.
Config scope: the **default config only** (`tree/config/default.yaml`: `voyage-4` at 1024 dims for search
and resolution embeddings, `gemini-3.5-flash-lite` as the LLM), verified across every module below and
both memory modes. No model or embedding-dimension matrix: Modal-served models and other Matryoshka sizes
are out of scope for now. Good: "`MEMORY_MODE=both` on the default config". Bad: "re-run every module for
256 / 512 / 2048 dims".

## Problem

E2E verification today is the prose in `.agents/skills/run-pipelines-e2e/SKILL.md` (≈ 200 lines), run
by hand over **live, drifting data** (`sources/backfill.yaml` + `listen.yaml`: RSS feeds, Reddit, 10K
arXiv rows; link-following turns 10 articles into ≈ 227 documents). So:

- **Nothing is asserted.** Row counts are pasted into a Log, never compared; "the top hit looks right" is
  the retrieval check. Two runs of one commit disagree because the corpus moved.
- **Nothing is measured.** Cost lives only in Opik spans, latency only in the Prefect UI; neither is read
  back, so a 3× regression ships unnoticed.
- **Nothing is scoped.** A chunking change and an MCP change run the same ritual.
- **It can test the wrong code.** The Docker `prefect-worker` serves the same deployments from the `main`
  checkout baked into its image and can claim a run meant for the branch (`tasks/done/129`, Log).

## Goal

One command that ingests a **pinned** corpus into an **isolated** stack, runs only the pipeline phases
the selected modules need, and logs a pass/warn/fail table per module plus cost and latency:

```bash
make memory-verify                              # all default modules, memory.mode from YAML
make memory-verify MODULES=data,storage         # only these silos (+ the phases they need)
make memory-verify MEMORY_MODE=graphrag
make memory-verify MEMORY_MODE=both             # rag, then graphrag — two processes, two reports
make memory-verify REUSE=yes MODULES=retrieval  # no ingest, no mutating checks: re-check tree_verify
```

### What it is — and is not

A **property verifier** — a high-level shell check — not an eval. It checks that data flows, has the
right *shape*, lands where it should, is indexed, is retrievable and is served, and what that costs and
how long it takes.

| Checks (yes) | Does not check (evals do) |
|---|---|
| counts / lengths in a range: "each doc has ≥ 1 parent, each parent ≥ 1 child" | exact chunk boundaries or counts |
| a field is present, typed, non-empty: `date` tz-aware, `embedding` 4098-byte `binData` | the *value* of a summary or embedding |
| referential integrity: no orphan child, no dangling edge | whether an extracted entity is *correct* |
| graphrag produced entities of registered types across the corpus | extraction precision / recall |
| 4–5 golden queries put an expected document in the top 3 | ranking metrics (nDCG, MRR) |
| cost under a hard ceiling; latency against a soft budget | tuned performance targets |

Good check: "every child `chunk`'s `parent_id` resolves to a parent row of the same document". Bad check:
"document 3 has exactly 17 children" — it breaks on any chunker tweak and proves nothing about correctness.

## The pinned corpus — `sources/end_to_end.yaml`

6 sources over 4 source types, picked from `light.yaml`, `backfill.yaml` and `data/notes/`:

| Type | Source | Why |
|---|---|---|
| `substack_article` ×2 | decodingai `context-engineering-2025s-1-skill`, `how-does-memory-for-ai-agents-work` | plain GET, no key; exercises LATENT reference stubs |
| `youtube_video` ×1 | `watch?v=Sntj4HmuykI` | Bright Data transcript backend (ADR-004) |
| `web` ×1 | anthropic.com `harness-design-long-running-apps` | type inference + main-content extraction |
| `local_file` ×2 | `data/notes/rdf-vs-labeled-property-graphs.md` (297 words), `agent-reasoning-memory-neo4j.md` (740 words) | local files; small, so graphrag LLM cost stays low |

Excluded on purpose: Reddit (threads drift), RSS (new posts daily), the HF dataset (a benchmark, not a
check). "Pinned" pins the **URIs**, not the bytes — the web page and the transcript can still change — so
value checks stay few and assert membership ("doc X in top 3"), never scores.

**Gap this plan closes.** `SourceEntry` (`tree/config/sources.py:101`) has six variants and none is a
file; local files enter only via the online pipeline / MCP `ingest_file`. Until task 1 lands,
`sources/end_to_end.yaml` fails `load_sources`. Add `LocalFileSource(type="local_file", uri=<path>)`
(`FileSource` is taken — `tree/data/online_pipeline.py:204`):

- The data worker resolves `uri` like `_resolve_source_path` (absolute, else repo-root-relative), **reads
  the file** and calls the existing `ingest-file-etl` flow (`data/file/file_pipeline.py`, which takes
  caller-read `content`) with the **absolute** path.
- So the natural key is `file:///<abs path>` (`file_source_uri` does not canonicalise — `data/file/file.py:62`),
  and the verifier derives the same key with the same function. The `title` is the filename
  (`file.py:120`), which is why golden queries match on `source_uri`, never title.
- Routed as its own `local_file` platform shard in `_partition_sources_by_platform`.
- ADR-003 Status-line note: "the source model gains `local_file` (task 202)".

## Isolation

The verifier never touches the operator's memory and never runs stale code. The stack is the verifier's
own, so every process gets an **explicit** env — not via `make`, whose `include .env` + `export`
(`apps/memory/Makefile:13-14`) overrides any inherited `MONGO_INITDB_DATABASE`.

1. **Private Prefect server.** `prefect server start --port <free>` with a temp `PREFECT_HOME`; its
   `PREFECT_API_URL` goes to serve, MCP and the verifier. Nothing else (the Docker worker, a serve from
   another worktree) can claim a run, and "every flow run on this server" is exactly this verify run
   (the approach `tasks/done/141` used on port 4201).
2. **Own database.** `MONGO_INITDB_DATABASE=tree_verify` in every child env and set on the
   `memory-verify` recipe line so the verifier's own `settings` singleton sees it. Preflight asserts
   `settings.mongo_initdb_database == "tree_verify"` in-process and greps each child's boot log for the
   same database name.
3. **Own processes, from the working tree.** The verifier spawns `python -m tree.orchestrator` (serve) and
   `scripts/serve_mcp.py` directly, health-waits them and kills all three (incl. the Prefect server) on
   exit. `TREE_PREFECT__OFFLINE_CRON_ACTIVE=false` so a schedule cannot fire mid-run.
4. **Own user** `verify@tree.local`, signed up idempotently. **Own Opik project** `tree-memory-verify`
   (every child *and* the verifier — `hybrid_search` is `@track`ed).
5. **Local only.** Preflight refuses on `.env.target=prod` or a `mongodb+srv` URI (AGENTS.md).

### Modes

`memory.mode` is fixed at import (`mcp/server.py:44`, `orchestrator.py:204`, index set bound in
`db.py:61-73`), so `MEMORY_MODE=both` is **two verifier processes** looped by the Makefile. Between them,
`reset_memory_mode` (`db.py:141`) on `tree_verify` drops only `memory` + `memory_clusters`: `documents`
survive, so the second mode re-extracts without re-scraping.

## Architecture

Business logic in `tree/verify/`, glue in `scripts/verify.py` (AGENTS.md: scripts hold no logic and call
`init_logger()`). All output goes through the logger, never `print`.

```
tree/verify/
  types.py      Check, CheckResult(status: pass|warn|fail|skip, detail), ModuleReport, RunReport (Pydantic)
  registry.py   MODULES: name -> (needs: set[Phase], run: async fn); default set vs opt-in
  runner.py     preflight -> stack up -> ONE offline run with the union of phases -> module checks -> report
  stack.py      private Prefect server, serve, MCP server subprocesses; health-wait; teardown
  metrics.py    Prefect flow-run timings, query latency, Opik cost read-back
  report.py     logged table + .tree/verify/<UTC-stamp>-<mode>.json
  modules/      preflight.py data.py memory.py storage.py retrieval.py mcp.py orchestration.py clustering.py
```

Config: a `verify:` section in `tree/config/default.yaml`, loaded through `app_config.py` (budgets, cost
ceiling, golden queries, expected MCP tool names per mode).

Rules:

- **Phases run once, checks run many.** Modules declare needed phases (`data` → `run_data`; `memory`,
  `storage`, `retrieval`, `mcp` → + `run_extraction` + `run_indexing`; `clustering` → + `run_clustering`).
  The runner dispatches ONE `offline-pipeline` run with the union, then runs every selected module.
- **A failure stays local.** A failed phase marks dependent modules `skip` with the reason ("retrieval:
  skipped — indexing phase FAILED"), not 40 red rows. A failed source (e.g. the YouTube transcript) fails
  one `data` check and its documents are excluded from downstream per-document checks.
- **Mutating checks run last** and are skipped under `REUSE=yes`.
- Checks read MongoDB through the app's Beanie models and helpers, not hand-rolled queries.

## Modules and their checks

Thresholds live in `verify:`; ranges below are illustrative.

### `preflight` (always)
Local target; Mongo ping + replica set (mongot needs it); private Prefect server healthy; DB name is
`tree_verify` everywhere; keys present for the corpus (Voyage, Gemini, Bright Data). No Opik key →
cost checks `warn: n/a`, never `fail`.

### `data` — data pipeline → `documents`
- One non-LATENT `Document` per corpus entry, matched by `source_uri` (files via `file_source_uri(abs)`),
  with the expected `source_type`, and `ingest_error is None`.
- Per document: `title` non-empty, `content` ≥ 200 chars, `date` tz-aware, `user_id` = the verify user.
- The Substack documents produced ≥ 1 LATENT stub (range, not value).
- *Mutating, idempotency:* re-dispatch the data phase → the corpus document count is unchanged.

### `memory` — memory pipeline → `memory` (branches on mode)
Both modes:
- Per ingested document: exactly 1 `document` row, ≥ 1 parent, every parent ≥ 1 child; every child's
  `parent_id` resolves to a parent of the same document (no orphans).
- Row ids match `{user_id}:{type}:{source_uri}[:p{i}[:c{j}]]` (`entities/memory.py:183`).
- No pending documents: `_resolve_pending_document_ids(verify user) == []` (pending = the doc id is in no
  `memory.sources` array, `memory/graph/sharding.py:129`).

`rag`: `edge` count == 0, no entity rows.

`graphrag` (corpus-level — extraction is an LLM, so per-document misses are `warn`):
- ≥ 1 entity across the corpus, every entity `type` ∈ `NODE_REGISTRY`, `person:self` exists.
- Every edge's endpoints exist (no dangling) and its `type` ∈ `EDGE_REGISTRY`; ≥ 1 `mentions` edge.
- Per document without an entity or a `mentions` edge → `warn`.

### `storage` — how data is stored in MongoDB
- `vector_index` exists, `numDimensions` == the embedding model's dims, filter paths present, queryable;
  `text_search_index` exists and is queryable; no leftover `text_index` (ADR-015).
- `documents` has `user_source_uri_unique` on `(user_id, source_uri)` (ADR-010).
- Every child (and in `graphrag` every entity) has `embedding` as `binData` of 4 × dims + 2 bytes (4098 for
  1024); parents and document rows have none.
- No classic-index check on `memory`: `init_mongodb` creates `memory_indexes(mode)` in whichever process
  connects, the verifier included, so the check would be vacuous.
- *Mutating, idempotency:* re-dispatch indexing → the count of rows with an embedding is unchanged and the
  phase reports 0 embedded.

### `retrieval` — how data is retrieved (in-process, the function MCP calls)
- Golden queries (`verify.golden_queries`, one per source type) → the expected `source_uri` among the top-3
  parents, `outcome: found`. E.g. "what is context engineering" → the context-engineering article; "RDF
  triples versus labeled property graphs" → the RDF note; "harness design for long-running agent apps" →
  the Anthropic post. The YouTube query is written after the first run, from the transcript.
- Nonsense ("zzzq wamble frobnitz") → `outcome: nothing_found`, `parents: []`.
- Shape: each parent has score, title, heading path, ≥ 1 matched child; `search_mode == "hybrid"`.
- `graphrag`: `query_memory` / `deep_search_memory` return non-empty, well-formed JSON for one golden
  query (shape only).
- Latency: 3 runs per golden query, median reported.

### `mcp` — the FastMCP server, over streamable HTTP
- Via `fastmcp.Client` with the `horizon-actor-email` header: `list_tools` == the expected **name** set
  (`rag` 8, `graphrag` 13 — `tests/unit/mcp/test_tool_gating.py:149`; the skill's "14" is stale).
- No header → `configuration_error` (ADR-014).
- `search_memory` golden query → `outcome: found`; blank query → `{"error_type": "invalid_input",
  "retryable": false, …}` envelope, not a protocol error (ADR-008).
- `visualize_memory_structure` → a `graphs://…html.gz` link that resolves. (`visualize_memory_embeddings`
  only with `clustering`, as it has nothing to draw without a clustering run.)
- *Mutating:* `ingest_file` of a corpus file by its absolute path → `duplicate: true`, `flow_run_id: null`;
  `ingest_conversation` of the unit fixture transcript with a **per-run** `session_uri` → `duplicate:
  false` + a `flow_run_id` that reaches COMPLETED (the online pipeline end to end); a second call →
  `duplicate: true`.
- Excluded: `search_web` / `scrape_web` (external, unpinned, write nothing).

### `orchestration` — Prefect × MongoDB × FastMCP
- Every flow run on the private server is `COMPLETED`; none `FAILED` / `CRASHED`.
- The offline run's child phase runs are exactly the requested phases (ADR-007).
- The MCP-dispatched online run is on the same server and its document row exists in `tree_verify`.

### `clustering` (opt-in)
`TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5` in the serve env; ≥ 1 cluster; every child has
`cluster_id` and 2D `viz`; a re-run logs `clustering UP TO DATE`; `visualize_memory_embeddings` returns a
link. Allows ~40 s of numba compile on a fresh env.

## Metrics — cost and latency

| Metric | Source | Gate |
|---|---|---|
| Phase latency (data / extraction / indexing / clustering) | Prefect API: child flow-run start/end | soft budget → `warn` |
| Online ingest latency | the MCP-dispatched run | soft budget → `warn` |
| Query latency | in-process `hybrid_search`, median of 3 per golden query | soft budget → `warn` |
| Cost (USD + tokens) | Opik `search_spans(project_name="tree-memory-verify", filter_string='start_time >= "<run start>"', max_results=<large>)`, summed `total_estimated_cost` + usage, grouped by `model` / `provider` (cost sits on the leaf model spans, not the flow root span that carries `metadata.pipeline`) | hard ceiling → `fail` |

- Voyage cost is computed from the YAML price map and is 0 for an unmapped model
  (`models/voyage_embedding.py:66`), so "Voyage cost > 0" is a check. Gemini cost relies on Opik's genai
  integration — the first run confirms it is populated; until then a 0 there is `warn`.
- Opik writes asynchronously: the read-back polls until the span count stops growing (≤ 60 s), else
  `warn: cost incomplete`.
- Budgets and the ceiling are **set from the first real run**, not guessed. Only the ceiling fails a run (a
  runaway loop or a wrong model is a bug); latency and cost are otherwise reported, not tuned.

## Output

A logged table — module × pass / warn / fail / skip, with the reason for every non-pass — then phase
latencies, query latency, cost by model, and the JSON report path. Exit 0 when no `fail`, 1 otherwise;
`warn` never fails.

## Changes to existing files

- `sources/end_to_end.yaml` — new (in this change).
- `tree/config/sources.py`, `tree/data/offline_pipeline.py` — `LocalFileSource` and its shard route.
- `tree/config/default.yaml` + `app_config.py` — the `verify:` section.
- `apps/memory/Makefile` + root `Makefile` — `verify` / `memory-verify` (`MODULES`, `MEMORY_MODE`, `REUSE`).
- `.agents/skills/run-pipelines-e2e/SKILL.md` — shrinks to: when to run, the command, reading the table,
  the module ↔ path map below, and the manual-only leftovers (Modal model deploys, embedding-model
  migration). Everything the verifier automates is deleted (AGENTS.md: prefer removing instructions).
  The stale "14 tools" goes with it.
- `AGENTS.md` "Verification cadence" step 4 → `make memory-verify MODULES=<touched modules>`, with the
  required explanation and examples. Good: "touched `memory/rag/chunking.py` → `MODULES=memory,storage`".
  Bad: "ran the pipeline and it looked fine".
- `docs/adrs/003_*.md` — Status-line note. `apps/memory/README.md` — one row for the command.
- Unit tests for `tree/verify/` pure logic (phase union, skip propagation, cost aggregation) and for
  `LocalFileSource` — via `/squid-testing-python`.

## Module ↔ code-path map (pick `MODULES` from `git diff`)

| Path touched | Modules |
|---|---|
| `tree/data/**`, `config/sources.py`, `sources/end_to_end.yaml` | data, memory |
| `tree/memory/rag/{chunking,cleaning,structure,load}.py`, `memory/pipeline.py` | memory, storage |
| `tree/memory/graph/**` | memory (graphrag), retrieval (graphrag) |
| `tree/memory/rag/{embedding,indexing}.py`, `entities/memory.py`, `models/*embedding*` | storage, retrieval |
| `tree/memory/rag/{search,retrieval}.py` | retrieval, mcp |
| `tree/mcp/**` | mcp |
| `tree/offline.py`, `online.py`, `orchestrator.py`, `flow_runs.py` | orchestration, data |
| `tree/memory/clustering/**` | clustering |

## Task breakdown (split into `tasks/2xx-*.md` once approved)

1. `LocalFileSource` + shard route + unit tests + ADR-003 note.
2. `tree/verify/` skeleton (types, registry, runner, stack, report), `make memory-verify`; modules
   `preflight` + `data`.
3. Modules `memory` + `storage`.
4. Module `retrieval` + golden queries in `verify:`.
5. Modules `mcp` + `orchestration`.
6. Metrics: Prefect latency, query latency, Opik cost read-back; first real run sets budgets + ceiling.
7. Opt-in `clustering`; slim the skill, AGENTS.md, README; full `MEMORY_MODE=both` run recorded in the Log.

## Acceptance Criteria

- [ ] `make memory-verify MEMORY_MODE=both` on a clean local stack exits 0, logs both tables, writes two
      JSON reports, and leaves the `tree` database untouched (per-collection counts before == after).
- [ ] It passes while the Docker `tree-prefect-worker` is running (the private server isolates it).
- [ ] `MODULES=<m>` alone dispatches only the phases `<m>` needs.
- [ ] `REUSE=yes MODULES=retrieval` dispatches no flow run and runs no mutating check.
- [ ] Two sanity breaks flip the expected module (recorded in the Log): a golden query's `source_uri`
      changed → `retrieval` fails; a ceiling of `$0.0001` → the run fails on cost.
- [ ] The run-pipelines-e2e skill is shorter than today's and points at the command.

## Open questions

1. YouTube golden query — written after the first run, from its transcript.
2. Should a PR require `MEMORY_MODE=both`, or only the mode its change touches? (`both` doubles extraction.)

## Log

### 2026-12-05 — Plan reviewed by an advisor model; revised

Blocking findings adopted: `make`'s `include .env`/`export` defeats env-var DB isolation → explicit child
envs + preflight assert; the Docker worker races a local `serve` for the same deployments → a private
Prefect server (not `STOP_DOCKER_WORKER`); "which process ran the flow" is not checkable (Prefect's runner
never sets `infrastructure_pid`) → check dropped; `memory.mode` is import-time → `both` is two processes.
Facts corrected: graphrag registers 13 tools; `Document` has no extraction status (use
`_resolve_pending_document_ids`); file `source_uri` is not canonicalised and the title is the filename;
`FileSource` already exists → `LocalFileSource`; row-id format; Opik field is `total_estimated_cost` and
cost sits on model spans. Cut: `hook` module, `DEGRADED=yes`, provenance check, per-tool MCP latency,
report deltas, the break-test matrix; `memory_rag` + `memory_graphrag` merged into `memory`; the classic
index check (vacuous); 10 → 3 latency repeats; invented cost/time numbers.

### 2026-12-05 — Implemented; first real runs

`make memory-verify MEMORY_MODE=both` passes in this sandbox: rag 153 s / $0.0008 (voyage-4 only),
graphrag 169 s / $0.041 (gemini-3.5-flash-lite $0.0407 + voyage-4). Phase latency: data 42–52 s,
extraction 18–33 s, indexing 1 s, online ingest 15 s, query p50 100–485 ms. Ceiling pinned at $0.25 and
soft budgets at ~3x these numbers. The YouTube golden query was added from the transcript after the first
ingest; `REUSE=yes MODULES=retrieval` confirms all five hit within the top 3.
The first run failed only on sandbox network (`www.decodingai.com`, `www.youtube.com` refused by the agent
proxy; allowed in the dev environment since) and on one verifier bug (pymongo async `list_indexes()` is a
coroutine), fixed before the passing runs.
