# Chapter 5: Building Your Personal Assistant With Agentic RAG

## Guides

1. [Setting Up the Memory Pipeline](01_setup_memory_pipeline.md), section 5.2.1
2. [Deploying Embedding Models on Modal](02_deploying_embedding_models_on_modal.md), section 5.2.4
3. [Deploying the Memory Pipeline to Prefect Cloud](03_deploy_memory_pipeline_to_prefect_cloud.md), section 5.2.6
4. [Deploying the MCP Server](04_deploying_mcp_server.md), section 5.4.4

## Code

- [`apps/memory/src/tree/memory/pipeline.py`](../apps/memory/src/tree/memory/pipeline.py): the memory ingestion pipeline
- [`apps/memory/src/tree/memory/rag/`](../apps/memory/src/tree/memory/rag): chunking, indexing, and hybrid search
- [`apps/memory/src/tree/mcp/`](../apps/memory/src/tree/mcp): the MCP server and its tools
- [`apps/memory/deploy/modal_vllm_embedding.py`](../apps/memory/deploy/modal_vllm_embedding.py): the Modal embedding service
- [`.mcp.json`](../.mcp.json): the MCP server entries
- [`.agents/skills/tree-memory/`](../.agents/skills/tree-memory): the memory skill for the harness

## Reference

- [`apps/memory/README.md`](../apps/memory/README.md): the memory app's configuration, commands and deployments

## Commands

The guides give the arguments each target needs.

- `make memory-run-memory-pipeline`
- `make memory-run-indexing-pipeline`
- `make memory-search`
- `make memory-visualize-structure`
- `make memory-visualize-embeddings`
- `make memory-deploy-model`
- `make memory-serve-mcp`
