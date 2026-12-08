# Chapter 5: Building Your Personal Assistant With Agentic RAG

## Quick start

Turn the ingested documents into a searchable memory and query it. It needs a `VOYAGE_API_KEY` in `.env` (step 1 of [Setting Up the Memory Pipeline](01_setup_memory_pipeline.md)) and the local stack and the user from [Chapter 2](../ch02/README.md#quick-start).

```bash
make memory-run-pipeline SOURCE_FILE="sources/light.yaml"
make memory-search QUERY="AI agents"
make memory-visualize-structure
```

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 5, "Building Your Personal Assistant With Agentic RAG", of the book "Building Agentic Systems".

1. Read README.md, AGENTS.md, and chapters/ch05/README.md.
2. Check that the local setup from setup/README.md is done on my machine. If it is not,
   take me through it first.
3. Run the Quick start of chapters/ch05/README.md with me, then walk me through the chapter's
   guides in order. Ask before starting a guide marked Bonus.
4. After the run, search the memory with a question of mine and show me which chunks
   came back.
5. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
6. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
7. Use the local environment (make env-local). Ask before any step that deploys to the
   cloud or costs money.
```

## Guides

1. [Setting Up the Memory Pipeline](01_setup_memory_pipeline.md), section 5.2.1
2. Bonus: [Deploying Embedding Models on Modal](02_bonus_deploying_embedding_models_on_modal.md), section 5.2.4 (optional)
3. [Deploying the Memory Pipeline to Prefect Cloud](03_deploy_memory_pipeline_to_prefect_cloud.md), section 5.2.6
4. [Deploying the MCP Server](04_deploying_mcp_server.md), section 5.4.4

## Code

- [`apps/memory/src/tree/memory/pipeline.py`](../../apps/memory/src/tree/memory/pipeline.py): the memory ingestion pipeline
- [`apps/memory/src/tree/memory/rag/`](../../apps/memory/src/tree/memory/rag): chunking, indexing, and hybrid search
- [`apps/memory/src/tree/mcp/`](../../apps/memory/src/tree/mcp): the MCP server and its tools
- [`apps/memory/deploy/modal_vllm_embedding.py`](../../apps/memory/deploy/modal_vllm_embedding.py): the Modal embedding service
- [`.mcp.json`](../../.mcp.json): the MCP server entries
- [`.agents/skills/tree-memory/`](../../.agents/skills/tree-memory): the memory skill for the harness

## Commands

The guides give the arguments each target needs.

- `make memory-run-memory-pipeline`
- `make memory-run-indexing-pipeline`
- `make memory-search`
- `make memory-visualize-structure`
- `make memory-visualize-embeddings`
- `make memory-deploy-model`
- `make memory-serve-mcp`

## Reference

- [`apps/memory/README.md`](../../apps/memory/README.md): the memory app's configuration, commands and deployments

## Resources

Links for this chapter will be added here.
