# Chapter 5: Building your personal assistant with agentic RAG

## Quick start

Turn the ingested documents into a searchable memory and query it. It needs a `VOYAGE_API_KEY` in `.env` (step 1 of [Setting up the memory pipeline](01_setup_memory_pipeline.md)) and the local stack and the user from [Base setup](../../setup/README.md).

```bash
make memory-run-pipeline SOURCE_FILE="sources/light.yaml"
make memory-search QUERY="AI agents"
make memory-visualize-structure
```

Expected outcome: the run ends with `Done. Flow completed successfully.`, the search prints the best matching chunks, and the structure of your memory opens in your browser.

Duplicates are not ingested again. If you ran the Chapter 3 backfill, the first command also embeds its ~10,000 documents, which takes about 10 minutes on Tier 1.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 5, "Building your personal assistant with agentic RAG", of the book "Agent Engineering".

1. Read README.md, AGENTS.md, and chapters/ch05/README.md.
2. Run make check-setup. If it prints a [FAIL], apply the fix printed under it. If nothing
   is set up yet, take me through setup/README.md first.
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

1. [Setting up the memory pipeline](01_setup_memory_pipeline.md), section 5.2
2. [Running the memory pipeline](02_running_memory_pipeline.md), section 5.2
3. Bonus: [Deploying embedding models on Modal](03_bonus_deploying_embedding_models_on_modal.md), section 5.2.3 (optional)
4. [Deploying the memory pipeline to Prefect Cloud](04_deploy_memory_pipeline_to_prefect_cloud.md), section 5.2.5
5. [Running the MCP server](05_running_mcp_server.md)
6. Bonus: [Running the MCP server from Pi](06_bonus_running_mcp_server_from_pi.md) (optional)
7. [Deploying the MCP server](07_deploying_mcp_server.md), section 5.4.4
8. Bonus: [Searching and scraping the web from the CLI](08_bonus_searching_the_web.md) (optional)

## Code

- [`apps/memory/src/tree/memory/pipeline.py`](../../apps/memory/src/tree/memory/pipeline.py): the memory ingestion pipeline
- [`apps/memory/src/tree/memory/rag/`](../../apps/memory/src/tree/memory/rag): chunking, indexing, and hybrid search
- [`apps/memory/src/tree/mcp/`](../../apps/memory/src/tree/mcp): the MCP server and its tools
- [`apps/memory/deploy/modal_vllm_embedding.py`](../../apps/memory/deploy/modal_vllm_embedding.py): the Modal embedding service
- [`.mcp.json`](../../.mcp.json) and [`.pi/mcp.json`](../../.pi/mcp.json): the MCP server entries for Claude Code and Pi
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
- `make memory-search-web`
- `make memory-scrape-web`

## Resources

### Learn more

- [You Said No MCP!](https://earendil.com/posts/you-said-no-mcp/): keeping tool output out of the context window
- [Chunking Strategies to Improve LLM RAG Pipeline Performance](https://weaviate.io/blog/chunking-strategies-for-rag): Weaviate's chunking guide
- [Evaluating Chunking Strategies for Retrieval](https://www.trychroma.com/research/evaluating-chunking): Chroma's chunking benchmark
- [Contextual Retrieval](https://www.anthropic.com/engineering/contextual-retrieval): Anthropic's method for adding document context to each chunk
- [Voyage AI contextualized chunk embeddings](https://docs.voyageai.com/docs/contextualized-chunk-embeddings): document context inside the embedding model
- [Voyage AI text embeddings](https://docs.voyageai.com/docs/embeddings): the embedding models used in the chapter
- [Reciprocal Rank Fusion](https://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf): the paper behind hybrid search fusion
- [Deploying to FastMCP Gateway](https://gofastmcp.com/docs/deployment/fastmcp-gateway): the FastMCP deployment docs
- [Building Great Agent Skills: The Missing Manual](https://www.youtube.com/watch?v=UNzCG3lw6O0): the talk behind the skill checklist

### Tools and services

- [MTEB leaderboard](https://huggingface.co/spaces/mteb/leaderboard): comparing embedding models
- [OpenRouter embedding rankings](https://openrouter.ai/rankings/embeddings): which embedding models are used most
- [FastMCP Gateway](https://www.prefect.io/fastmcp): the managed service for hosting the MCP server, formerly Prefect Horizon
- [Pi](https://pi.dev): the open-source harness
