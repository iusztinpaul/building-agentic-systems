# Env-target switch (mirrors root Makefile): .env.target == "prod" selects ../../.env.prod, otherwise ../../.env.
ENV_TARGET := $(strip $(shell cat ../../.env.target 2>/dev/null))
ifeq ($(ENV_TARGET),prod)
ENV_FILE := ../../.env.prod
else
ENV_FILE := ../../.env
endif

ifeq (,$(wildcard $(ENV_FILE)))
$(error Root $(notdir $(ENV_FILE)) file is missing. From the repo root run: "cp .env.example $(notdir $(ENV_FILE))" and fill in the missing values.)
endif

include $(ENV_FILE)

# VERIFY=yes aims any target at the database, user and mode of the last
# `make verify` run, and at its Prefect server while that run is held (HOLD=yes).
ifeq ($(VERIFY),yes)
ifeq ($(ENV_TARGET),prod)
$(error VERIFY=yes is local only: the verifier never runs against production.)
endif
ifeq (,$(wildcard .tree/verify/drive.env))
$(error No .tree/verify/drive.env yet. Run "make memory-verify" first.)
endif
include .tree/verify/drive.env
endif

export

export UV_PROJECT_ENVIRONMENT=.venv
export VIRTUAL_ENV=.venv
export PYTHONPATH = ./src/

.PHONY: tests

# --- Default Values ---

QA_FOLDERS := src/ tests/ scripts/ deploy/
DIR_PATH ?= inputs/tests/00_debug
HUMAN_FEEDBACK ?=
TRANSPORT_ARG := $(if $(TRANSPORT),--transport $(TRANSPORT),)

# --- Utilities ---

help: # Display memory-app targets.
	@grep -E '^[a-zA-Z0-9 _-]+:.*#'  Makefile | sort | while read -r l; do printf "\033[1;32m%s\033[00m:%s\n" "$$(echo $$l | cut -f 1 -d':')" "$$(echo $$l | cut -f 2- -d'#')"; done

build: # Build the project (incl. the modal extra).
	uv sync --extra modal


# --- Tests & QA ---

tests: # Run the unit test suite.
	uv run pytest

pre-commit: # Run pre-commit hooks.
	uv run pre-commit run --all-files

format-fix: # Auto-format Python code using ruff formatter.
	uv run ruff format $(QA_FOLDERS)

lint-fix: # Auto-fix linting issues using ruff linter.
	uv run ruff check --fix $(QA_FOLDERS)

format-check: # Check code formatting without making changes using ruff formatter.
	uv run ruff format --check $(QA_FOLDERS)

lint-check: # Check code for linting issues without fixing them using ruff linter, and the import layering using import-linter.
	uv run ruff check $(QA_FOLDERS)
	uv run lint-imports --no-cache


# --- Infrastructure ---
#
### --- Modal ---

deploy-model: # Serve ONE Modal catalog model — embedding or LLM — on Modal as its own app (ep-tree-<model>). The driver asks Modal first and logs ONE `Routing ...` line: a Dedicated Endpoint when Modal can serve the model, else our App for the entry's kind (vLLM for embeddings, SGLang for LLMs). Requires MODEL=<repo_id>, e.g. MODEL=Qwen/Qwen3-Embedding-0.6B. Optional SERVING=endpoint|app pins the path for THIS command only (an ops escape hatch; nothing records it). DRY_RUN=yes logs the (redacted) modal command and exits 0 without starting modal. FORCE=yes deploys over a name that is already live on Modal — it never overrides the `tree-` ownership check.
	@if [ -z "$(MODEL)" ]; then echo 'USAGE: make memory-deploy-model MODEL=<repo_id> [SERVING=endpoint|app] [DRY_RUN=yes] [FORCE=yes]'; exit 1; fi
	uv run python scripts/modal_model.py deploy --model "$(MODEL)" $(if $(SERVING),--serving "$(SERVING)",) $(if $(filter yes,$(DRY_RUN)),--dry-run,) $(if $(filter yes,$(FORCE)),--force,)

deploy-model-test: # Smoke-test a served model through proxy-token auth; the entry's KIND picks the test. Embedding model: health, /v1/embeddings, native dimensions, client-side Matryoshka truncation when the entry lists sizes, relevant-vs-unrelated sanity, 401 without a token. LLM: health, one JSON-mode /v1/chat/completions (the request ModalLLM sends), 401 without a token. Requires MODEL=<repo_id>.
	@if [ -z "$(MODEL)" ]; then echo 'USAGE: make memory-deploy-model-test MODEL=<repo_id>'; exit 1; fi
	uv run python scripts/modal_model.py test --model "$(MODEL)"

deploy-model-stop: # Stop one catalog model on Modal, path-blind: the Dedicated Endpoint if it is one, else the App — only ever a `tree-` name, so an Endpoint you made by hand is never stopped. Requires MODEL=<repo_id>; no SERVING= needed. DRY_RUN=yes logs both modal commands and exits 0 without starting modal. No FORCE= here: a stop has nothing to force.
	@if [ -z "$(MODEL)" ]; then echo 'USAGE: make memory-deploy-model-stop MODEL=<repo_id> [SERVING=endpoint|app] [DRY_RUN=yes]'; exit 1; fi
	uv run python scripts/modal_model.py stop --model "$(MODEL)" $(if $(SERVING),--serving "$(SERVING)",) $(if $(filter yes,$(DRY_RUN)),--dry-run,)

### --- MongoDB ---

check-db: # Read-only connectivity check against the configured MongoDB target (follows .env.target). Pings, lists databases + collection counts; exits non-zero on failure.
	uv run python scripts/check_db.py

### --- MongoDB Atlas IaC ---
# Manage the shared Atlas cluster through code. Requires Atlas service-account
# creds MDB_MCP_API_CLIENT_ID / MDB_MCP_API_CLIENT_SECRET (in .env / .env.prod).
# Defaults target project "Tree" / cluster "tree" (Free tier, GCP, WESTERN_EUROPE);
# override with ATLAS_ARGS="--tier M10 --provider AWS --region US_EAST_1 ...".

atlas-up: # Create the Atlas cluster (idempotent) + seed DB user + IP access list, wait until IDLE.
	uv run python deploy/atlas_cluster.py up $(ATLAS_ARGS)

atlas-update: # PATCH the Atlas cluster to match the spec (e.g. tier change), wait until IDLE.
	uv run python deploy/atlas_cluster.py update $(ATLAS_ARGS)

atlas-status: # Print the Atlas cluster state and connection strings.
	uv run python deploy/atlas_cluster.py status $(ATLAS_ARGS)

atlas-down: # Delete the Atlas cluster (irreversible; pass ATLAS_ARGS=--yes to skip the prompt).
	uv run python deploy/atlas_cluster.py down $(ATLAS_ARGS)

### --- Prefect Orchestration ---

serve-workflows: # LOCAL dev: serve workflow deployments from local code (point PREFECT_API_URL at the local server via make local-start). Do NOT run against the Cloud workspace managed by deploy-prefect-setup-up.
	uv run python -m tree.orchestrator

deploy-prefect: # CD entrypoint: push code/spec updates to the Cloud managed deployments (needs only PREFECT_API_URL/PREFECT_API_KEY). Assumes deploy-prefect-setup-up has run. Used by .github/workflows/cd.yml on push to main. Optional GROUPS=data|memory (comma-separated) deploys only those pipelines; unset deploys all.
	GROUPS="$(GROUPS)" uv run python deploy/prefect_pipelines.py

deploy-prefect-setup-up: # IaC: provision the Prefect Cloud Managed work pool + config blocks + embedding-requests rate limit + deployments (idempotent). Needs PREFECT_API_URL/KEY, GITHUB_PAT, and the app runtime env (Mongo creds, VOYAGE/GOOGLE/BRIGHTDATA/OPIK keys). Optional GROUPS=data|memory deploys only those pipelines; unset deploys all.
	GROUPS="$(GROUPS)" uv run python deploy/prefect_pipelines_setup.py up

deploy-prefect-setup-update: # IaC: re-deploy code/spec only to the managed pool (assumes the pool + blocks exist). Optional GROUPS=data|memory.
	GROUPS="$(GROUPS)" uv run python deploy/prefect_pipelines_setup.py update

deploy-prefect-setup-status: # IaC: print the managed work pool, the embedding-requests limit, each deployment's work-pool binding + git ref, and any ORPHAN deployment on the pool (CD never deletes one). Optional GROUPS=data|memory.
	GROUPS="$(GROUPS)" uv run python deploy/prefect_pipelines_setup.py status

deploy-prefect-setup-down: # IaC: delete the managed deployments + work pool + embedding-requests limit. Add YES=1 to skip the prompt. Optional GROUPS=data|memory tears down only those pipelines and keeps the pool and limit.
	GROUPS="$(GROUPS)" uv run python deploy/prefect_pipelines_setup.py down $(if $(YES),--yes,)


# --- Users & Session ---

signup: # Create a user (idempotent on USER_IDENTIFIER) and set it current. Requires USER_IDENTIFIER=<email>. Optional NAME="Display Name".
	@if [ -z "$(USER_IDENTIFIER)" ]; then echo 'USAGE: make signup USER_IDENTIFIER=<handle e.g. email> [NAME="Display Name"]'; exit 1; fi
	uv run python scripts/signup.py signup --user-identifier "$(USER_IDENTIFIER)" $(if $(NAME),--name "$(NAME)",)

set-current-user: # Point the current-user session at an existing user. Requires USER_IDENTIFIER=<email> or USER_ID=<oid>.
	@if [ -z "$(USER_IDENTIFIER)" ] && [ -z "$(USER_ID)" ]; then echo 'USAGE: make set-current-user USER_IDENTIFIER=<email> | USER_ID=<oid>'; exit 1; fi
	uv run python scripts/signup.py set-current $(if $(USER_IDENTIFIER),--user-identifier "$(USER_IDENTIFIER)",) $(if $(USER_ID),--user-id "$(USER_ID)",)

whoami: # Print the current user (id, identifier, name).
	uv run python scripts/signup.py whoami


# --- Pipelines ---
# Each target is a thin shim over its same-named script, which itself just
# dispatches tree/online.py / tree/offline.py or a core deployment. All take
# MODE=offline (default) | MODE=online; shared shorthands:
PIPELINE_MODE = --mode "$(or $(MODE),offline)"
USER_FLAGS = $(if $(USER_ID),--user-id "$(USER_ID)",) $(if $(USER_IDENTIFIER),--user-identifier "$(USER_IDENTIFIER)",)
OFFLINE_SOURCE_FLAGS = $(foreach f,$(SOURCE_FILE),--source-file "$(f)") $(foreach u,$(URI),--uri "$(u)")
ONLINE_SOURCE_FLAGS = $(if $(SOURCE),--source "$(SOURCE)",) $(if $(TITLE),--title "$(TITLE)",)

run-pipeline: # FULL pipeline end-to-end (data ingest -> extraction -> indexing; memory queryable after). MODE=offline (default): ONE offline-pipeline run with all three phases on, over SOURCE_FILE="..." and/or URI="..." (default: backfill+listen); extraction fan-out width is extraction.num_shards in default.yaml. MODE=online: ONE online-pipeline run for SOURCE="<url|path>" [TITLE="..."] with extraction + indexing inline. Forwards USER_ID/USER_IDENTIFIER.
	uv run python scripts/run_pipeline.py $(PIPELINE_MODE) $(USER_FLAGS) $(OFFLINE_SOURCE_FLAGS) $(ONLINE_SOURCE_FLAGS)

run-data-pipeline: # DATA pipeline only (sources -> `documents`; NO extraction/indexing). MODE=offline (default): ONE offline-pipeline run with the extraction phase OFF over SOURCE_FILE="..." and/or URI="..." (default: backfill+listen set). MODE=online: ingest ONE source realtime; SOURCE="<url|path>" [TITLE="..."]. Forwards USER_ID/USER_IDENTIFIER.
	uv run python scripts/run_data_pipeline.py $(PIPELINE_MODE) $(USER_FLAGS) $(OFFLINE_SOURCE_FLAGS) $(ONLINE_SOURCE_FLAGS)

run-memory-pipeline: # MEMORY pipeline (`documents` -> the `memory` collection: document/parent/child rows, plus entities and edges in `graphrag`; + the indexing phase) as ONE offline-pipeline run with the data phase OFF. MODE=offline (default): all PENDING docs (optionally narrowed with DOC_IDS="id1,id2" or SOURCE_URIS="<uri>[,<uri2>]"; fan-out width = extraction.num_shards in default.yaml). MODE=online: exactly DOC_IDS="<id>[,<id2>]" (the id printed by run-data-pipeline MODE=online) and/or SOURCE_URIS="<uri>[,<uri2>]" (the source_uri an ingest receipt carries) - one of the two is required. Forwards USER_ID/USER_IDENTIFIER.
	uv run python scripts/run_memory_pipeline.py $(PIPELINE_MODE) $(USER_FLAGS) $(if $(DOC_IDS),--doc-ids "$(DOC_IDS)",) $(if $(SOURCE_URIS),--source-uris "$(SOURCE_URIS)",)

run-indexing-pipeline: # INDEXING phase only (embeddings backfill, search indexes), as ONE offline-pipeline run with the data + extraction phases OFF (needs served workflows). Works after either offline or online extraction; no modes. Forwards USER_ID/USER_IDENTIFIER.
	uv run python scripts/run_indexing_pipeline.py $(USER_FLAGS)

reset-embeddings: # EMBEDDING RESET for one user: empties every persisted vector (child chunks + entity nodes) and clears children's cluster_id/viz so make memory-run-indexing-pipeline re-embeds them with the CURRENT models.search_embedding. Needed after changing the embedding model or the Embedding role — rows carry no model stamp. Dry run unless CONFIRM=yes. Forwards USER_ID/USER_IDENTIFIER.
	uv run python scripts/reset_embeddings.py $(USER_FLAGS) $(if $(filter yes,$(CONFIRM)),--yes,)

reset-mode: # MODE RESET for ALL users (memory.mode is one per deployment, ADR-006): drops `memory` + `memory_clusters` and keeps `documents` + `users`, so every document is pending again and the next make memory-run-memory-pipeline rebuilds the current user's memory in the CONFIGURED mode. Switch the mode FIRST (YAML or TREE_MEMORY__MODE in the serving shell), then run this, then re-serve + run the pipeline. Dry run unless CONFIRM=yes, on every target (prints the target + counts either way, plus a PROD warning on prod / mongodb+srv).
	uv run python scripts/reset_mode.py --env-target "$(if $(filter prod,$(ENV_TARGET)),prod,local)" $(if $(CONFIRM),--confirm "$(CONFIRM)",)

run-clustering-pipeline: # CLUSTERING phase only (UMAP + HDBSCAN over child-chunk embeddings, plain `Cluster N` names, no LLM -> `memory_clusters` + each chunk's cluster_id/viz), as ONE offline-pipeline run with the data + extraction + indexing phases OFF (needs served workflows). The on-demand twin of the nightly cron's clustering. Cached: with no new/re-embedded/deleted chunk and the same UMAP/HDBSCAN config, it skips (no UMAP fit). Forwards USER_ID/USER_IDENTIFIER.
	uv run python scripts/run_clustering_pipeline.py $(USER_FLAGS)


# --- Dream Consolidation ---

run-dream-consolidation: # Trigger the dream-consolidation fan-out ETL via Prefect (all active users). No USER_ID.
	uv run python scripts/run_dream_consolidation.py

# --- Querying ---

visualize-structure: # Render the MEMORY STRUCTURE of one user as an interactive HTML file under `.tree/graphs/` and open it, following memory.mode: in `rag` the document → parent chunk → child chunk tree (edges drawn from parent_id), in `graphrag` the knowledge graph. No QUERY: the 1000 most-recent documents (query.cli_max_docs; the MCP tools keep query.full_graph_max_docs = 250), 100 shown (MAX_DOCS=N overrides). QUERY="…" narrows to the search results (rag: the retrieved parents + their documents and children; graphrag: the expanded subgraph); the Documents slider then ranks by relevance. OUTPUT=<path> pins the file. Defaults to the current user; USER_ID=<oid> / USER_IDENTIFIER=<email> override.
	uv run python scripts/visualize_structure.py $(USER_FLAGS) $(if $(QUERY),--query "$(QUERY)",) $(if $(TOP_K),--top-k "$(TOP_K)",) $(if $(MAX_DOCS),--max-docs "$(MAX_DOCS)",) $(if $(OUTPUT),--output "$(OUTPUT)",)

search: # Search one user's memory and print the ranked parent chunks as TEXT (score, title, heading path, 300-char excerpt, matched children) — Parent-document retrieval, identical in both modes. Requires QUERY="…"; TOP_K=N caps the parents. Defaults to the current user; USER_ID / USER_IDENTIFIER override.
	@if [ -z "$(QUERY)" ]; then echo 'USAGE: make memory-search QUERY="your query" [TOP_K=10]'; exit 1; fi
	uv run python scripts/search_memory.py $(USER_FLAGS) --query "$(QUERY)" $(if $(TOP_K),--top-k "$(TOP_K)",)

visualize-embeddings: # Render the EMBEDDING MAP of one user (the latest clustering run) as an interactive HTML file under `.tree/graphs/` and open it. Plots the chunks of EVERY document (the MCP tool keeps query.full_graph_max_docs = 250) — the header says "N of M chunks"; the legend counts the whole run. READS the run, never computes coordinates: with no run yet it prints only the "x/y chunks don’t have a 2D embedding" warning and exits 1; chunks ingested since a run are left off and the same warning is the first output line. HULLS=true outlines each cluster, OUTPUT=<path> pins the file. QUERY="…" [TOP_K=N] draws the matched chunks over every other chunk in grey (the MCP tool shows the matches alone). Defaults to the current user; override with USER_ID=<oid> or USER_IDENTIFIER=<email>.
	uv run python scripts/visualize_embeddings.py $(USER_FLAGS) $(if $(QUERY),--query "$(QUERY)",) $(if $(TOP_K),--top-k "$(TOP_K)",) $(if $(filter true,$(HULLS)),--hulls,) $(if $(OUTPUT),--output "$(OUTPUT)",)

search-web: # On-demand Bing web search via Bright Data SERP. Pass QUERY="your query" [NUM_RESULTS=10] [COUNTRY=us] [LANGUAGE=en] [INGEST=true] [INGEST_TOP_K=N] [INGEST_URLS="a,b,c"]. INGEST=true stores the pages for the current user as ONE data-only offline-pipeline run (needs served workflows); make memory-run-memory-pipeline then makes them searchable. Forwards USER_ID/USER_IDENTIFIER.
	@if [ -z "$(QUERY)" ]; then echo 'USAGE: make search-web QUERY="your query"'; exit 1; fi
	uv run python scripts/search_web.py $(USER_FLAGS) --query "$(QUERY)" \
		$(if $(NUM_RESULTS),--num-results $(NUM_RESULTS),) \
		$(if $(COUNTRY),--country $(COUNTRY),) \
		$(if $(LANGUAGE),--language $(LANGUAGE),) \
		$(if $(filter true,$(INGEST)),--ingest,) \
		$(if $(INGEST_TOP_K),--ingest-top-k $(INGEST_TOP_K),) \
		$(if $(INGEST_URLS),--ingest-urls "$(INGEST_URLS)",)

scrape-web: # On-demand scrape of one or more URLs via Bright Data Web Unlocker (no ingestion). Pass URLS="a,b,c" [DATA_FORMAT=markdown|html] [MAX_CHARS=30000] [TIMEOUT=60].
	@if [ -z "$(URLS)" ]; then echo 'USAGE: make scrape-web URLS="https://a,https://b"'; exit 1; fi
	uv run python scripts/scrape_web.py --urls "$(URLS)" \
		$(if $(DATA_FORMAT),--data-format $(DATA_FORMAT),) \
		$(if $(MAX_CHARS),--max-chars $(MAX_CHARS),) \
		$(if $(TIMEOUT),--timeout $(TIMEOUT),)

# MEMORY_MODE=both runs rag, then graphrag (two processes: the mode is fixed at
# import); the second pass starts from the first pass's documents, so nothing is scraped twice.
VERIFY_ENV_TARGET = --env-target "$(if $(filter prod,$(ENV_TARGET)),prod,local)"

verify: # END-TO-END VERIFIER over the pinned corpus (sources/end_to_end.yaml) in an isolated stack: its own Prefect server, the tree_verify DB, the verify@tree.local user, the tree-memory-verify Opik project. Logs a pass/warn/fail table per module + cost + latency; exit 1 on any fail. MODULES=data,memory,storage,retrieval,mcp,orchestration[,clustering] (default: all but clustering). MEMORY_MODE=rag|graphrag|both (default: memory.mode in YAML). REUSE=yes re-checks tree_verify without dispatching. FROM_DOCUMENTS=yes keeps the stored documents and skips the data phase. HOLD=yes keeps the stack up after the checks, for manual `make memory-<target> VERIFY=yes` checks, until its process is killed (one mode only).
	@modes="$(if $(filter both,$(MEMORY_MODE)),rag graphrag,$(MEMORY_MODE))"; \
	from_docs="$(if $(filter yes,$(FROM_DOCUMENTS)),--from-documents,)"; status=0; \
	for m in $${modes:-default}; do \
		if [ "$$m" = default ]; then mode_env=""; else mode_env="TREE_MEMORY__MODE=$$m"; fi; \
		env $$mode_env uv run python scripts/verify.py $(VERIFY_ENV_TARGET) $(if $(MODULES),--modules "$(MODULES)",) $(if $(filter yes,$(REUSE)),--reuse,) $(if $(filter yes,$(HOLD)),--hold,) $$from_docs || status=1; \
		from_docs="--from-documents"; \
	done; \
	exit $$status

verify-doctor: # Can a verify run start here? Runs the verifier's preflight alone (local target, MongoDB, replica set, mongot, no other run, no leftover processes, API keys) and reports what tree_verify holds. Starts nothing, resets nothing; exit 1 on any fail.
	uv run python scripts/verify.py --doctor $(VERIFY_ENV_TARGET)

verify-cleanup: # Remove what a KILLED verify run left behind: its recorded processes (matched by pid + start time, never by name), its lock and its private PREFECT_HOME. Leaves a live run alone and keeps every report and log under .tree/verify/.
	uv run python scripts/verify.py --cleanup $(VERIFY_ENV_TARGET)

verify-scope: # Print the memory-verify modules a change needs, from the files changed since BASE (default: origin/main). The labeled-PR E2E workflow uses the same mapping (verify.scope in default.yaml).
	uv run python scripts/verify_scope.py --base "$(or $(BASE),origin/main)"

# stdio reads TREE_USER_IDENTIFIER from .env (exported by this Makefile); over
# HTTP the gateway (Horizon) or the client (local) sends horizon-actor-email.
serve-mcp: # Serve the MCP server. Optional TRANSPORT=stdio|http|sse|streamable-http.
	uv run python scripts/serve_mcp.py $(TRANSPORT_ARG)
