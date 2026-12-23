---
name: run-pipelines-e2e
description: "Run the real memory pipelines end-to-end: serve, data, memory, indexing, query. Use when a feature is done and needs e2e verification before a PR, or when asked to run a pipeline."
---

# Run the pipelines end-to-end

`make memory-help` lists every target with its arguments. By default, test as the "Paul Iusztin" user.

## 1. Pick the memory mode

`memory.mode` is `rag` by default. For `graphrag`, export `TREE_MEMORY__MODE=graphrag` for every command of the run: serve, pipeline, query, and MCP. Otherwise the pipeline and the reader disagree about what is in the collection. The pipeline reads the mode from the shell that serves, not from the shell that dispatches.

Reset the memory when you switch modes, as rows left over from the other mode make every count meaningless:

```bash
export TREE_MEMORY__MODE=graphrag
make memory-reset-mode                # dry run, exits 1
make memory-reset-mode CONFIRM=yes    # drops the memory of all users
make memory-serve-workflows &         # restart it, so it reads the new mode
make memory-run-pipeline              # rebuilds everything
```

Read the dry run's `env target:` before you confirm, as `CONFIRM=yes` drops on production too. Report its row counts. You don't need to sign users up again.

To verify a change in both modes, do steps 2 to 4 once per mode, with a reset in between.

## 2. Serve the workflows

```bash
make memory-serve-workflows &
```

This process executes the runs. If one is already running, stop it first, as it runs the old code.

The Docker `prefect-worker` that `make local-start` starts runs the code copied into its image. With only that worker up, a run passes and proves nothing about your changes. Serve from the checkout or worktree you want to verify, as shown in [Rebuilding the worker](../../../setup/02_the_local_stack.md#rebuilding-the-worker).

## 3. Run a pipeline

Use the `make` targets, not `prefect deployment run`, as they stream the logs and errors to your terminal. Every offline target needs the served workflows.

- **In one run.** `make memory-run-pipeline`, or `make memory-run-pipeline MODE=online SOURCE="<url|path>"` for one source.
- **Step by step.** `make memory-run-data-pipeline`, then `make memory-run-memory-pipeline`, then `make memory-run-indexing-pipeline`.

Clustering is optional and runs after indexing, as it needs the embeddings:

```bash
make memory-run-clustering-pipeline
```

Three outcomes look like failures and are not:

- `clustering UP TO DATE` means that no chunk and no clustering setting changed.
- The first run on a fresh environment spends about 40 seconds compiling before it clusters.
- A corpus with fewer chunks than `min_cluster_size` (15) is skipped. For a small one, export `TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5` in the serving shell.

## 4. Verify the result

### Rows

Count the rows of the `memory` collection with `mongosh`, grouped by `kind`, `type`, and `subtype`. In `rag`, expect:

- no `edge` rows
- no `embedding` field on documents and parent chunks
- an `embedding` of `{$type: "binData"}` on every child chunk, 4098 bytes for 1024 dimensions

### Search and pictures

```bash
make memory-search QUERY="test query"
make memory-visualize-structure                      # the most recent documents
make memory-visualize-structure QUERY="test query"   # the search results
make memory-visualize-embeddings HULLS=true          # only if you clustered
```

With an empty memory or a query that finds nothing, `memory-visualize-structure` prints one line, writes no file, and exits 1. To check a file without a browser, run headless Chrome with `--dump-dom` over it and look for `<body data-layout="live" data-docs="D/D">`.

`memory-visualize-embeddings` warns about chunks that `don’t have a 2D embedding`. Two cases are expected:

- With no clustering run, it prints only the warning and exits 1.
- After any ingest, the warning is the first output line. Ingest one document to see it, then cluster again to clear it.

### MCP server

Serve it in the same mode. If port 8000 is taken, prefix `FASTMCP_PORT=<n>` and change the URL below:

```bash
make memory-serve-mcp TRANSPORT=streamable-http
```

Over HTTP, every call must carry the `horizon-actor-email` header, or each tool answers `configuration_error`. `--env-file` loads the identifier, which a bare `uv run` does not:

```bash
uv --directory apps/memory run --env-file ../../.env python - <<'EOF'
import asyncio, os
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
async def main() -> None:
    transport = StreamableHttpTransport("http://127.0.0.1:8000/mcp", headers={"horizon-actor-email": os.environ["TREE_USER_IDENTIFIER"]})
    async with Client(transport) as client:
        print(len(await client.list_tools()), "tools")
        print((await client.call_tool("visualize_memory_embeddings", {"hulls": True})).content[0].text)
asyncio.run(main())
EOF
```

The answer must carry the same warning as the CLI. It names no local path, only a `graphs://<token>.html.gz` link that expires in about 5 minutes. The stdio server needs no header, as it reads `TREE_USER_IDENTIFIER` from `.env`.

### Tool answers

Read the named JSON field, not the prose. `outcome` and `search_mode` exist only in `rag`.

- **Duplicate receipt.** Ingest the same URL twice. The first answers `"duplicate": false` and a `flow_run_id`. The second answers `"duplicate": true` and `"flow_run_id": null`, and starts no run. Both carry the same `source_uri`.
- **No hits.** An on-topic query answers `"outcome": "found"`. Nonsense, such as `"zzzq wamble frobnitz"`, answers `"outcome": "nothing_found"` and `"parents": []`.
- **Text-only search.** Drop the vector index and search again. The answer carries `"search_mode": "text_only"` and is not empty. Restore the index before you do anything else:

  ```bash
  mongosh "mongodb://$MONGO_INITDB_ROOT_USERNAME:$MONGO_INITDB_ROOT_PASSWORD@localhost:$MONGO_PORT/?directConnection=true" \
    --quiet --eval 'db.getSiblingDB("tree").memory.dropSearchIndex("vector_index")'
  make memory-run-indexing-pipeline   # rebuilds it
  ```

  The line that says the index is ready prints in the `make memory-serve-workflows` terminal, not in the streamed logs. Locally, it says that the index `reports neither 'status' nor 'queryable'`, which is expected.

- **Error.** A blank `search_memory` query answers `{"error_type": "invalid_input", "retryable": false, "message": …}`, never an MCP protocol error.

### Session-end hook

Pipe the `SessionEnd` JSON in, as Claude Code does:

```bash
echo '{"session_id":"e2e-1","transcript_path":"tests/unit/mcp/fixtures/session_end_transcript.jsonl","cwd":"'"$PWD"'","hook_event_name":"SessionEnd","reason":"other"}' \
  | uv --directory apps/memory run python scripts/hook_session_end.py tree-memory
```

Expect the line `Ingested session claude-session://e2e-1 duplicate=False flow_run_id=…` in under 60 seconds. Run it again for `duplicate=True`. Once the run finishes, `make memory-search` must find a phrase from the transcript. Every failure also exits 0, so read the log, not the exit code.

## 5. After you change the embedding model

Nothing detects a half-migrated database. Until you embed the rows again, search compares vectors from two models, and `min_vector_score` may hide every result. Run this once per user:

```bash
make memory-reset-embeddings                      # dry run, prints the row count and exits 1
make memory-reset-embeddings CONFIRM=yes
make memory-run-indexing-pipeline                 # `Embedded N nodes` must match the dry run's count
make memory-run-clustering-pipeline               # without it, the embedding map stays stale
```

Between the reset and the indexing run, search is text-only.

## 6. Models on Modal

Follow [Deploying embedding models on Modal](../../../chapters/ch05/03_bonus_modal_embeddings.md), which covers the setup, the expected output, and the gotchas. The same commands serve LLMs:

```bash
make memory-deploy-model MODEL=Qwen/Qwen3-Embedding-0.6B
make memory-deploy-model-test MODEL=Qwen/Qwen3-Embedding-0.6B
make memory-deploy-model-stop MODEL=Qwen/Qwen3-Embedding-0.6B  # always, as a GPU bills while it is up
```

- `Still cold` and `Provisioning` lines are not failures. The test waits both out.
- The `Routing …` line, `modal endpoint list`, and `modal app list` are the only record of how a model is served.
- Preview a command only with `DRY_RUN=yes`. A fake `modal` on `PATH` does not work, as `make` and `uv run` put `.venv/bin` first, so the real CLI deploys.

## 7. Clean up

Stop the serve process, any MCP server you started, and every Modal model you deployed. Delete `apps/memory/.tree/graphs/*.html`.
