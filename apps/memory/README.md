# Tree Memory

The memory half of **Tree: Your Rooted Personal Assistant**. A Python app that ingests documents from multiple sources, turns them into memory, indexes it for hybrid search on MongoDB, and exposes it over a [FastMCP](https://gofastmcp.com/) server.

Setup and step-by-step instructions live in the [guides](../../README.md#guides), starting with [Local Setup](../../guides/0_0_0_local_setup.md). This file is the reference for the memory app's commands, entry points, and gotchas. The code is the source of truth for everything else.

## What this app contains

- **Data pipelines** (`src/tree/data/`): one Prefect flow per source, normalizing everything into the `documents` collection.
- **Memory pipeline** (`src/tree/memory/pipeline.py`): turns `documents` into the `memory` collection.
  - `src/tree/memory/rag/`: clean → chunk (parent/child) → embed children → load rows, plus hybrid search and parent-document retrieval.
  - `src/tree/memory/graph/`: what `graphrag` mode adds on top, such as LLM entity extraction, resolution, dedup, and graph expansion.
- **MCP server and CLIs** (`src/tree/mcp/`, `scripts/`): the FastMCP server exposing the memory tools, plus the scripts behind every `make memory-*` target.

## Requirements

Follow [Local Setup](../../guides/0_0_0_local_setup.md). All `make memory-*` targets run from the repo root, and `make memory-help` lists them.

## Configuration

| Where | What |
|---|---|
| [`src/tree/config/default.yaml`](src/tree/config/default.yaml) | App config: models, chunking, query tuning, concurrency, Prefect, MCP, and the Modal catalog. Point `APP_CONFIG_PATH` at another YAML to replace it. |
| Repo-root [`sources/`](../../sources) | Data-ingestion sources: `backfill.yaml` (one-shot), `listen.yaml` (polled RSS, the only file the nightly cron loads), and `light.yaml` (a small first run). |
| Repo-root `.env` | Secrets and infra endpoints. See [`.env.example`](../../.env.example). |

Any YAML key can be overridden with a `TREE_<SECTION>__<KEY>` env var, such as `TREE_MEMORY__MODE=graphrag`.

> **Gotcha.** Set a `TREE_…` override where the flow runs, not where you type `make`. A `make memory-run-*` command only dispatches the run and forwards no environment. Locally, export it in the shell running `make memory-serve-workflows` and restart it. On Prefect Cloud, put it in the deployment's environment.

## Memory modes

`memory.mode` in `default.yaml` decides how much of the memory half runs:

| | `rag` (default) | `graphrag` |
|---|---|---|
| **Pipeline** | clean → chunk → embed children → load rows | the same, then LLM entity extraction, resolution, and dedup |
| **Writes to `memory`** | document, parent chunk, and child chunk rows | the same rows plus entity nodes and edges |
| **Retrieval** | hybrid search over children, returning whole parents | the same, then graph expansion |
| **MCP tools** | 8 | 13 |

There is no migration between modes. Switching is a reset and a re-ingest, for all users:

```bash
export TREE_MEMORY__MODE=graphrag     # or set it in the YAML
make memory-reset-mode                # dry run
make memory-reset-mode CONFIRM=yes    # drops `memory` and `memory_clusters`, keeps `documents` and `users`
make memory-serve-workflows &
make memory-run-pipeline
```

> **Gotcha.** `CONFIRM=yes` drops on whichever environment is active, production included. Read the dry run's `env target:` line first.

## Running the pipelines

The pipelines are Prefect deployments registered in [`src/tree/orchestrator.py`](src/tree/orchestrator.py), so a worker must be serving them (see [Local Setup](../../guides/0_0_0_local_setup.md#the-local-stack-behind-make-local-start)). Every command runs as the current user. Override it with `USER_ID=<oid>` or `USER_IDENTIFIER=<email>`.

| Step | Command |
|---|---|
| Everything, end to end | `make memory-run-pipeline` |
| Data: sources → `documents` | `make memory-run-data-pipeline` |
| Memory: `documents` → `memory` rows, then indexing | `make memory-run-memory-pipeline` |
| Indexing: missing embeddings + search indexes | `make memory-run-indexing-pipeline` |
| Clustering: the data behind the embedding map | `make memory-run-clustering-pipeline` |

Selecting what to ingest:

```bash
make memory-run-pipeline                                          # default: backfill.yaml + listen.yaml
make memory-run-pipeline SOURCE_FILE="sources/light.yaml"         # a chosen file
make memory-run-data-pipeline URI="https://news.site/post"        # ad-hoc URLs, combinable with SOURCE_FILE
make memory-run-pipeline MODE=online SOURCE="https://example.com/some-post"   # one source on demand
make memory-run-pipeline MODE=online SOURCE="/path/to/notes.md" TITLE="My notes"
make memory-run-memory-pipeline DOC_IDS="<id>[,<id2>]"            # only these documents
```

The nightly cron (`prefect.offline_cron`, 3 AM UTC) ships paused. Set `prefect.offline_cron_active: true` and deploy again to turn it on.

### Changing the embedding model

Vectors from different models are not comparable, and `memory` rows carry no model stamp. After changing `models.search_embedding`, reset and re-embed:

```bash
make memory-reset-embeddings                # dry run
make memory-reset-embeddings CONFIRM=yes    # removes the vectors, for one user
make memory-run-indexing-pipeline
make memory-run-clustering-pipeline         # only if you use the embedding map
```

Until the indexing run finishes, search works on the text leg only.

## Inspecting the memory

```bash
make memory-search QUERY="AI agents" TOP_K=5          # ranked parent chunks as text
make memory-visualize-structure                       # document → chunk tree, or the knowledge graph in graphrag
make memory-visualize-structure QUERY="AI agents"     # narrowed to the search results
make memory-visualize-embeddings HULLS=true           # the embedding map of the latest clustering run
```

Both views write an interactive HTML file under `.tree/graphs/` and open it.

> **Gotcha.** The embedding map only reads the latest clustering run. With no run, it prints "N/N chunks don’t have a 2D embedding" and exits. Chunks ingested since the last run are left off the map until the next one.

> **Gotcha.** Clustering is skipped below `memory.clustering.hdbscan.min_cluster_size` (default 15) embedded chunks. The first run on a machine also takes about 40 seconds to compile.

## MCP server

```bash
make memory-serve-mcp                             # stdio (default)
make memory-serve-mcp TRANSPORT=streamable-http
```

The repo-root [`.mcp.json`](../../.mcp.json) already wires it up, so Claude Code and the harness spawn it on their own. The entry point is [`src/tree/mcp/server.py`](src/tree/mcp/server.py). The server resolves the user per request: over stdio from `TREE_USER_IDENTIFIER` in `.env`, over HTTP from Horizon's `horizon-actor-email` header.

The registered tools depend on the memory mode:

- **Both modes (8 tools):** `search_memory`, `search_web`, `scrape_web`, `ingest_url`, `ingest_file`, `ingest_conversation`, `visualize_memory_structure`, `visualize_memory_embeddings`.
- **`graphrag` only (5 more, 13 total):** `query_memory`, `deep_search_memory`, `review_list_pending`, `review_confirm`, `review_reject`.

Every tool answers a failure as data, `{"error_type": …, "retryable": true|false, "message": …}`. Retry the same call only when `retryable` is true.

The two web tools also have CLIs. Neither writes to memory unless you ask for it:

```bash
make memory-search-web QUERY="MongoDB Atlas vector search" NUM_RESULTS=5
make memory-search-web QUERY="MongoDB Atlas vector search" INGEST=true INGEST_TOP_K=2
make memory-scrape-web URLS="https://example.com,https://www.iana.org/help/example-domains"
```

They need `BRIGHTDATA_API_KEY` plus `BRIGHTDATA_SERP_ZONE` for search and `BRIGHTDATA_UNLOCKER_ZONE` for scraping.

### SessionEnd hook

The repo-root `.claude/settings.json` wires Claude Code's `SessionEnd` to [`scripts/hook_session_end.py`](scripts/hook_session_end.py), which stores the session's user and assistant text as one `ingest_conversation` call. It always exits 0, skips transcripts under 200 words, and works against the local server only. To turn it off, set `"disableAllHooks": true` in `.claude/settings.local.json`.

## Serving models on Modal (optional)

To serve an embedding model, follow [Deploying Embedding Models on Modal](../../guides/5_2_4_deploying_embedding_models_on_modal.md). The same commands serve an LLM from `modal.llm_models` in `default.yaml`:

```bash
make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-test MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-stop MODEL=LiquidAI/LFM2.5-350M
```

Then set `models.llm: {provider: modal, model: LiquidAI/LFM2.5-350M}` to send every LLM call to your own server instead of Gemini.

The driver is [`scripts/modal_model.py`](scripts/modal_model.py). It tries a Modal dedicated endpoint first and falls back to our own apps in [`deploy/`](deploy): vLLM for embeddings, SGLang for LLMs. `SERVING=endpoint|app` forces the route for one command.

> **Gotcha.** A gated or private Hugging Face model needs `HF_TOKEN`. A gated base model must be served with `SERVING=app`.

> **Gotcha.** A run whose model is on Modal warms the server before the first document and fails with zero documents attempted if it never warms. The MCP server does not warm it, so the first search after an idle period waits for the boot.

## Testing

```bash
make memory-tests                                   # unit suite, needs the local MongoDB
make memory-format-fix && make memory-lint-fix
make pre-commit
```

Tests mirror the source tree under `tests/unit/<area>/`. There is no integration suite: end-to-end verification means running the real pipelines.

> **Gotcha.** Run the tests on the local environment (`make env-local`), never against Atlas.

## Layout

```
apps/memory/
  src/tree/
    config/          # settings + YAML loader + default.yaml
    entities/        # Beanie ODMs shared across the app
    data/            # one module per ingestion source
    memory/
      pipeline.py    # the memory Prefect flows
      rag/           # cleaning, chunking, embedding, search, retrieval, indexing
      graph/         # graphrag: extraction, resolution, dedup, consolidation
      clustering/    # the clustering run
      visualize/     # the structure view and the embedding map
    mcp/             # FastMCP server + tools
    models/          # LLM and embedding clients (Gemini, Voyage, Modal)
    orchestrator.py  # registers the Prefect deployments
  deploy/            # Modal apps, Prefect Cloud, and Atlas deploy scripts
  scripts/           # CLI entry points behind the make targets
  tests/unit/
  docker/Dockerfile  # image of the compose `prefect-worker`
  Makefile           # app-local targets
```
