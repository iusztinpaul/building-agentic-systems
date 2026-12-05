---
id: 202-memory-verify
status: pending
feature: memory-verify
---

# `make memory-verify`: a module-siloed, end-to-end verifier for the memory app over a pinned corpus

Tags: `verification`, `e2e`, `memory`, `prefect`, `mongodb`, `mcp`, `observability`
Depends on: —
Blocks: —
Scope: `apps/memory` only. The harness (`apps/harness`) is out of scope.

## Problem

E2E verification today is the prose in `.agents/skills/run-pipelines-e2e/SKILL.md` (≈ 200 lines). An
agent follows it by hand over **live, drifting data** (`sources/backfill.yaml` + `listen.yaml`: RSS
feeds, Reddit, 10K arXiv rows, link-following that turns 10 articles into ≈ 227 documents). So:

- **Nothing is asserted.** Row counts are pasted into a Log, never compared to anything; "the top hit
  looks right" is the retrieval check. Two runs of the same commit disagree because the corpus moved.
- **Nothing is measured.** Cost lives only in Opik spans, latency only in the Prefect UI; neither is
  read back, so a 3× cost or latency regression ships unnoticed.
- **Nothing is scoped.** A chunking change and an MCP change run the same 6-step ritual.

## Goal

One command that ingests a **pinned** corpus, runs only the pipeline phases the selected modules
need, and prints a pass/fail table per module plus cost and latency:

```bash
make memory-verify                                  # every module, memory.mode from YAML
make memory-verify MODULES=data,storage             # only these silos (+ the phases they need)
make memory-verify MEMORY_MODE=graphrag
make memory-verify MEMORY_MODE=both                 # rag, reset, graphrag — one report
make memory-verify REUSE=yes MODULES=retrieval      # skip ingest; check what is already in tree_verify
```

### What it is — and is not

A **property verifier** — a high-level shell check — not an eval. It checks that data flows, has the
right *shape*, lands where it should, is indexed, is retrievable and is served — plus what that costs
and how long it takes.

| Checks (yes) | Does not check (evals do) |
|---|---|
| counts / lengths within a range: "each doc has ≥ 1 parent, each parent ≥ 1 child" | exact chunk boundaries, exact counts |
| a field is present, typed, non-empty: `date` is tz-aware, `embedding` is 4098-byte `binData` | the *value* of a summary or embedding |
| referential integrity: no orphan child, no dangling edge | whether an extracted entity is *correct* |
| graphrag produced ≥ 1 entity of a registered type per doc | extraction precision / recall |
| 4–6 golden queries put an expected document in the top 3 | ranking quality metrics (nDCG, MRR) |
| cost ≤ a hard ceiling, latency vs a soft budget | tuned performance targets |

Good check: "every `chunk` row with `subtype: child` has a `parent_id` that resolves to a parent row
of the same document". Bad check: "document 3 has exactly 17 children" — it breaks on any chunker
tweak and says nothing about correctness.

## The pinned corpus — `sources/end_to_end.yaml`

6 sources over 4 source types, picked from `light.yaml`, `backfill.yaml` and `data/notes/`:

| Type | Source | Why |
|---|---|---|
| `substack_article` ×2 | decodingai `context-engineering-2025s-1-skill`, `how-does-memory-for-ai-agents-work` | plain GET, no key; exercises latent-reference stubs |
| `youtube_video` ×1 | `watch?v=Sntj4HmuykI` | Bright Data transcript backend (ADR-004) |
| `web` ×1 | anthropic.com `harness-design-long-running-apps` | type inference + main-content extraction |
| `file` ×2 | `data/notes/rdf-vs-labeled-property-graphs.md` (297 words), `agent-reasoning-memory-neo4j.md` (740 words) | local files, small so graphrag LLM cost stays low |

Excluded on purpose: Reddit (the user's call — threads drift), RSS (new posts daily), the HF dataset (a
benchmark, not a check).

**Gap this plan closes:** `SourceEntry` (`apps/memory/src/tree/config/sources.py`) has no `file`
variant — local files enter only through the online pipeline / MCP `ingest_file`. Add
`FileSource(type="file", uri=<repo-relative or absolute path>)` and route a `file` shard to the existing
`ingest-file-etl` flow (`data/file/file_pipeline.py`) in `_partition_sources_by_platform`. Small, typed,
and it lets one offline run ingest the whole corpus. It is also useful outside verification.

"Pinned" pins the **URIs**, not the bytes: the web page and the YouTube transcript can still change.
That is why value checks stay few and assert membership ("doc X in top 3"), never scores.

## Isolation

The verifier must never touch the operator's memory, and must never test stale code.

1. **Own database.** Every process the verifier starts gets `MONGO_INITDB_DATABASE=tree_verify`. A mode
   switch inside `tree_verify` is a free `drop` — no `reset-mode` on the real `tree` DB, no other user
   affected.
2. **Own user.** `verify@tree.local`, signed up idempotently at start.
3. **Own serve process, from the working tree.** The verifier spawns `serve-workflows` itself (with the
   mode, DB and Opik project env vars) and kills it on exit — this removes the skill's biggest gotcha
   (the Docker `prefect-worker` runs the `main` checkout baked into its image). Preflight refuses to run
   while the Docker `tree-prefect-worker` container is up, because both register the same deployment
   names. `STOP_DOCKER_WORKER=yes` stops it and restarts it on exit.
4. **Local only.** Preflight refuses when `.env.target` is `prod` or the URI is `mongodb+srv` (AGENTS.md:
   tests never write to prod; M0 caps search indexes).
5. **Own Opik project.** `OPIK_PROJECT_NAME=tree-memory-verify`, so the cost read-back filters by project
   + the run's time window and never mixes in real traffic.

## Architecture

Business logic in `apps/memory/src/tree/verify/`, glue in `apps/memory/scripts/verify.py`
(AGENTS.md: scripts hold no logic and call `init_logger()`).

```
tree/verify/
  types.py        Check, CheckResult(status: pass|fail|warn|skip, detail), ModuleReport, RunReport (Pydantic)
  registry.py     MODULES: name -> (needs: set[Phase], modes: set[MemoryMode], run: async fn)
  runner.py       preflight -> reset -> run the UNION of needed phases once -> run module checks -> report
  stack.py        spawn/kill serve-workflows + MCP server subprocesses; health-wait
  metrics.py      Prefect flow-run timings, Opik cost read-back, query latency sampling
  report.py       console table + .tree/verify/<UTC-stamp>.json + delta vs the previous report
  modules/
    preflight.py data.py memory_rag.py memory_graphrag.py storage.py
    retrieval.py mcp.py orchestration.py clustering.py
config/verify.yaml   budgets, ceilings, golden queries, expected tool sets (AGENTS.md: config lives here)
```

Rules:

- **Phases run once, checks run many.** Modules declare the phases they need
  (`data` → `run_data`; `memory_*`/`storage` → + `run_extraction` + `run_indexing`; `retrieval`/`mcp`
  → same; `clustering` → + `run_clustering`). The runner dispatches ONE `offline-pipeline` run with the
  union and then runs every selected module's checks against the result. Checks are read-only except
  the ones marked *mutating* below, which run last.
- **A module never fails another.** A failed phase marks dependent modules `skip` with the reason, so
  the table says "retrieval: skipped — indexing phase FAILED", not 40 red rows.
- **Modes are a module attribute.** `memory_rag` runs only in `rag`, `memory_graphrag` only in
  `graphrag`; every other module branches internally where the mode changes the expectation (tool count,
  `edge` count).
- Checks query MongoDB through the same Beanie models / `db.py` helpers the app uses — no hand-rolled
  collection names.

## Modules and what each checks

Thresholds live in `config/verify.yaml`; numbers below are illustrative defaults.

### `preflight` (always runs)
- env target local, Mongo ping, replica set (mongot needs it), Prefect API healthy, no Docker worker
  (see Isolation), required keys present for the corpus (`VOYAGE_API_KEY`, `GOOGLE_API_KEY`/Gemini,
  Bright Data for YouTube). Opik key missing → cost checks become `warn: n/a`, not failures.

### `data` — data pipeline → `documents`
- One non-LATENT `Document` per corpus entry (6), matched by `source_uri` (files by resolved path);
  `source_type` per entry is the expected one (`substack`, `youtube`, `web`, `file`).
- Per document: `title` non-empty, `content` ≥ 200 chars, `date` tz-aware, `user_id` = verify user.
- Substack docs produced ≥ 1 LATENT stub (latent references work) — count is a range, not a value.
- `(user_id, source_uri)` unique: no duplicate natural keys (ADR-010).
- *Mutating, idempotency:* re-dispatch the data phase → `documents` count unchanged.

### `memory_rag` (mode `rag`) — memory pipeline → `memory`
- Per ingested document: exactly 1 `document` row, ≥ 1 parent `chunk`, every parent ≥ 1 child.
- Every child's `parent_id` resolves to a parent of the same document; no orphans either way.
- Row ids follow `<doc>:p{i}:c{j}`; parent `heading_path` present.
- `edge` count == 0; no entity rows.
- Every source document's extraction status is done (no PENDING left behind).

### `memory_graphrag` (mode `graphrag`)
- Everything structural from `memory_rag` except the edge rule, plus:
- ≥ 1 entity per document; every entity `type` ∈ `NODE_REGISTRY`; `person:self` exists for the user.
- Every edge's endpoints exist (no dangling); every edge `type` ∈ `EDGE_REGISTRY`; ≥ 1 `mentions` edge
  per document; `fact` nodes take part in no edge (ADR envelope rule).
- No extraction-value checks (which entities, which names) — that is the evals' job.

### `storage` — how data is stored in MongoDB
- Classic indexes on `memory` == `memory_indexes(mode)` (names + keys), on `documents` the
  `user_source_uri_unique` index.
- `vector_index` exists, `numDimensions` == `models.search_embedding` dims, filter paths present, and is
  queryable; `text_search_index` exists and is queryable; no leftover `text_index` (ADR-015).
- Every child (and in `graphrag` every entity) has `embedding` as `binData` of 4 × dims + 2 bytes
  (4098 for 1024); parents and document rows have NO `embedding`.
- *Mutating, idempotency:* re-dispatch indexing → logs `Embedded 0` / row count with embeddings unchanged.

### `retrieval` — how data is retrieved (in-process, the same functions MCP calls)
- Golden queries (`config/verify.yaml`, 4–6, one per source type), each → the expected document title in
  the top 3 parents, `outcome: found`. E.g. "what is context engineering" → *Context Engineering…*;
  "RDF triples versus labeled property graphs" → *RDF vs. Labeled Property Graphs*; "harness design for
  long-running agent apps" → the Anthropic post. The YouTube query is filled in from the transcript title
  when the corpus is first run.
- Nonsense ("zzzq wamble frobnitz") → `outcome: nothing_found`, `parents: []`.
- Response shape: every parent carries score, title, heading path, ≥ 1 matched child; `search_mode` is
  `hybrid`.
- `graphrag` extra: `query_memory` / `deep_search_memory` return non-empty, well-formed results for one
  golden query (shape only).
- Latency: N = 10 repeats per golden query → p50 / p95 (see Metrics).
- *Mutating, opt-in `DEGRADED=yes`:* drop `vector_index` → `search_mode: text_only`, results non-empty →
  re-run indexing to restore (and assert it is back). Off by default: it costs a re-index.

### `mcp` — the FastMCP server, over the real transport
- Spawn `serve-mcp TRANSPORT=streamable-http` on a free port; call through `fastmcp.Client` with the
  `horizon-actor-email` header.
- `list_tools` == the expected name set for the mode (`rag` 8, `graphrag` 14 — names, not just counts).
- No header → `configuration_error` (ADR-014).
- `search_memory` golden query → JSON with `outcome: found`; blank query →
  `{"error_type": "invalid_input", "retryable": false}` envelope, not a protocol error (ADR-008).
- `visualize_memory_structure` / `visualize_memory_embeddings` → a `graphs://…html.gz` link, and the
  download resolves within the TTL.
- *Mutating:* `ingest_file` of a corpus file → `duplicate: true`, `flow_run_id: null` (it is already
  ingested, so this checks the duplicate receipt without a new dispatch); `ingest_conversation` of the
  unit fixture transcript → `duplicate: false` + a `flow_run_id` that reaches COMPLETED (exercises the
  online pipeline end to end), then a second call → `duplicate: true`.
- `search_web` / `scrape_web` are excluded: external, unpinned, and they write nothing to memory.

### `orchestration` — Prefect × MongoDB × FastMCP wiring
- Every flow run created during the verify window is `COMPLETED`; none `FAILED` / `CRASHED`.
- The offline run's child phase runs are exactly the requested phases (ADR-007).
- Each child flow ran in the verifier's serve process (its infrastructure pid / hostname matches),
  proving the run executed working-tree code, not the Docker image.
- The MCP-dispatched online run is visible in Prefect and wrote to `tree_verify` (the doc row exists).

### `clustering` (opt-in: `MODULES=…,clustering`)
- Exports `TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5` to the serve process (corpus is small).
- ≥ 1 cluster in `memory_clusters`; every child has `cluster_id` and 2D `viz`; a re-run logs
  `clustering UP TO DATE`. First run allowed ~40 s of numba compile.

### `hook` (opt-in) — the session-end hook
- Pipe the `SessionEnd` fixture into `scripts/hook_session_end.py`: one receipt line, exit 0, < 60 s.

## Metrics — cost and latency

| Metric | Source | Reported as | Gate |
|---|---|---|---|
| Phase latency (data / extraction / indexing / clustering) | Prefect API: child flow-run `start_time`/`end_time` | seconds per phase | soft budget → `warn` |
| Online ingest latency | the MCP-dispatched run | seconds | soft budget → `warn` |
| Query latency | in-process `hybrid_search`, 10 repeats per golden query | p50 / p95 ms | soft budget → `warn` |
| MCP round-trip | client-side timing of each tool call | ms per tool | soft budget → `warn` |
| Cost | Opik REST: spans in project `tree-memory-verify` within the run window, summed `total_cost` + token usage, grouped by `metadata.pipeline` | USD + tokens per pipeline | hard ceiling (e.g. $0.50 per run) → `fail`; soft budget → `warn` |

Latency and cost are reported, not tuned: only the cost ceiling fails a run (a runaway loop or a wrong
model is a real bug). Every report prints the delta against the previous `.tree/verify/*.json` for the
same mode, so a 3× jump is visible even when it stays under budget.

Opik writes asynchronously: the read-back waits for `flush_opik()` in the serve process (on flow exit)
and polls until the span count stops growing (bounded, ≤ 60 s), else `warn: cost incomplete`.

## Output

```
memory-verify  mode=rag  corpus=sources/end_to_end.yaml  db=tree_verify  12m41s  $0.08

module          checks  pass  warn  fail  skip
preflight            6     6     0     0     0
data                 9     9     0     0     0
memory_rag           7     7     0     0     0
storage              8     8     0     0     0
retrieval           11    10     1     0     0   ⚠ p95 query latency 912 ms > budget 800 ms (prev 640 ms)
mcp                 10    10     0     0     0
orchestration        4     4     0     0     0

phase latency   data 94s  extraction 211s  indexing 48s
cost            $0.081 (extraction $0.064, indexing $0.017) — ceiling $0.50
report          .tree/verify/20261205T193012Z-rag.json
```

Exit 0 when no `fail`; 1 otherwise. `warn` never fails.

## Changes to existing files

- `sources/end_to_end.yaml` — new (done in this change).
- `config/sources.py` + `data/offline_pipeline.py` — the `file` source variant and its shard route.
- `apps/memory/Makefile` + root `Makefile` — `verify` / `memory-verify` targets
  (`MODULES`, `MEMORY_MODE`, `REUSE`, `DEGRADED`, `STOP_DOCKER_WORKER`).
- `.agents/skills/run-pipelines-e2e/SKILL.md` — shrinks to: when to run, the command, how to read the
  table, the module ↔ code-path map, and the manual-only leftovers (Modal model deploys, embedding-model
  migration). Everything the verifier automates is deleted from the prose (AGENTS.md: prefer removing
  instructions).
- `AGENTS.md` "Verification cadence" step 4 — "run `make memory-verify MODULES=<touched modules>`".
- `apps/memory/README.md` — one row for the command.
- Unit tests for `tree/verify/` pure logic (registry phase union, skip propagation, report diff, cost
  aggregation) — via `/squid-testing-python`.

## Module ↔ code-path map (lets an agent pick `MODULES` from `git diff`)

| Path touched | Modules |
|---|---|
| `tree/data/**`, `config/sources.py`, `sources/end_to_end.yaml` | data (+ memory_*) |
| `tree/memory/rag/{chunking,cleaning,structure,load}.py`, `memory/pipeline.py` | memory_rag, memory_graphrag, storage |
| `tree/memory/graph/**` | memory_graphrag, retrieval (graphrag) |
| `tree/memory/rag/{embedding,indexing}.py`, `entities/memory.py`, `models/*embedding*` | storage, retrieval |
| `tree/memory/rag/{search,retrieval}.py` | retrieval, mcp |
| `tree/mcp/**` | mcp |
| `tree/offline.py`, `online.py`, `orchestrator.py`, `flow_runs.py` | orchestration (+ data) |
| `tree/memory/clustering/**` | clustering |
| `tree/observability.py`, `models/**` | all (cost read-back) |

## Task breakdown (split into `tasks/2xx-*.md` once this plan is approved)

1. `file` source variant + shard route + unit tests.
2. `tree/verify/` skeleton: types, registry, runner, stack (serve / MCP subprocesses), report,
   `make memory-verify`; modules `preflight` + `data`.
3. Modules `memory_rag`, `memory_graphrag`, `storage`.
4. Module `retrieval` + golden queries in `config/verify.yaml`.
5. Module `mcp` + `orchestration`.
6. Metrics: Prefect latency, query/MCP latency, Opik cost read-back, report deltas.
7. Opt-in modules `clustering`, `hook`; `DEGRADED=yes`.
8. Slim the skill, AGENTS.md, README; first full run in both modes recorded in the Log.

## Acceptance Criteria

- [ ] `make memory-verify MEMORY_MODE=both` on a clean local stack exits 0, prints both tables, writes
      two JSON reports, and leaves the `tree` database byte-for-byte untouched (row counts before == after).
- [ ] Each module, run alone (`MODULES=<m>`), dispatches only the phases it needs.
- [ ] Breaking each layer flips exactly the expected module to `fail` (manual break tests, recorded in
      the Log): chunker emits a child without `parent_id` → `memory_*`; vector index dims mismatch →
      `storage`; a tool renamed → `mcp`; a golden query's expected doc removed from the corpus →
      `retrieval`; Docker worker running → `preflight`.
- [ ] Cost: run-level USD total and per-pipeline split printed; a ceiling of `$0.0001` fails the run.
- [ ] The run-pipelines-e2e skill is shorter than today's and references the command.

## Open questions

1. Golden query for the YouTube video — written after the first run, from its transcript.
2. Should `MEMORY_MODE=both` be the default for a PR? (Doubles time and extraction cost.)
3. Keep the `hook` module, or is the `mcp` module's `ingest_conversation` check enough?

## Log
