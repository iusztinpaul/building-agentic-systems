# Tree: Your Rooted Personal Assistant

[![CI](https://img.shields.io/github/actions/workflow/status/iusztinpaul/building-agentic-systems/ci.yml?branch=main&label=ci)](https://github.com/iusztinpaul/building-agentic-systems/actions)
[![License](https://img.shields.io/github/license/iusztinpaul/building-agentic-systems)](LICENSE)

Build a personal assistant rooted in a knowledge-graph memory, powered by ontologies, LLMs, and agents.

[How it works](#how-it-works) · [Guides](#guides) · [Repo layout](#repo-layout) · [Questions](#questions-and-contributing)

## What Tree is

Tree has two halves, wired together by [MCP](https://modelcontextprotocol.io/):

- **Memory** (`apps/memory/`) — a Python app that ingests documents from multiple sources (Substack, arXiv, files, conversations), turns them into memory (chunk rows in `rag` mode, plus an LLM-extracted knowledge graph in `graphrag`), indexes it for hybrid text + vector + graph search on MongoDB, and exposes the whole thing over a FastMCP server.
- **Harness** (`apps/harness/`) — a minimal TypeScript coding-agent (`tree` CLI, Bun + Ink) that spawns the memory's MCP server automatically and lets you query, explore, and write to the graph in natural language.

The goal: a personal assistant whose memory is a graph you own, queryable by any MCP-aware client (the bundled harness, Claude Code, Claude Desktop, Cursor, …).

## How it works

```mermaid
flowchart LR
  S[Sources] --> D[Data pipeline] --> DOC[(documents)]
  DOC --> M[Memory pipeline] --> MEM[(memory)]
  MEM --> MCP[MCP server] --> H[Harness / any MCP client]
```

- **Data pipeline** — Prefect flows that normalize every source into the `documents` MongoDB collection.
- **Memory pipeline** — cleans, chunks, and embeds the documents into the `memory` collection, then builds the text + vector search indexes.
- **MCP server** — FastMCP tools that search, visualize, and write to the memory.
- **Harness** — the `tree` agent that drives those tools in natural language.

Everything runs locally on Docker, or in the cloud on MongoDB Atlas, Prefect Cloud, and Prefect Horizon.

## Guides

The setup and run instructions follow the book's chapters. Each chapter folder holds its guides and a `README.md` that lists the code and commands the chapter covers. Start with Local Setup.

| Chapter | Guides | Main code |
| --- | --- | --- |
| [Setup](setup) | [Local Setup](setup/README.md) | [`docker-compose.yml`](docker-compose.yml), [`Makefile`](Makefile) |
| Chapter 1: Designing Your Personal Assistant | No code | |
| [Chapter 2: Ingesting Your Data](ch02) | [Run It First](ch02/01_run_it_first.md) | [`sources/`](sources), [`apps/memory/src/tree/data/`](apps/memory/src/tree/data) |
| [Chapter 3: Operating the Pipelines](ch03) | [Offline Batch Processing](ch03/01_offline_pipeline.md)<br>[Deploying MongoDB](ch03/02_deploying_mongodb.md)<br>[Deploying Prefect](ch03/03_deploying_prefect.md) | [`orchestrator.py`](apps/memory/src/tree/orchestrator.py), [`apps/memory/deploy/`](apps/memory/deploy) |
| Chapter 4: Agent Design Patterns | No code | |
| [Chapter 5: Building Your Personal Assistant With Agentic RAG](ch05) | [Setting Up the Memory Pipeline](ch05/01_setup_memory_pipeline.md)<br>[Deploying Embedding Models on Modal](ch05/02_deploying_embedding_models_on_modal.md)<br>[Deploying the Memory Pipeline to Prefect Cloud](ch05/03_deploy_memory_pipeline_to_prefect_cloud.md)<br>[Deploying the MCP Server](ch05/04_deploying_mcp_server.md) | [`apps/memory/src/tree/memory/`](apps/memory/src/tree/memory), [`apps/memory/src/tree/mcp/`](apps/memory/src/tree/mcp) |

## Repo layout

This is a monorepo. Each app owns its own build files; cross-app concerns stay at the root.

- `apps/memory/` — Python app (uv + Prefect + FastMCP). Reference: [`apps/memory/README.md`](apps/memory/README.md) (configuration, every Prefect deployment, the MCP tool catalogue).
- `apps/harness/` — TypeScript agent (Bun + Ink). Reference: [`apps/harness/README.md`](apps/harness/README.md) (modes, tools, permissions, sub-agents, hooks, sessions).
- `setup/`, `ch02/`, `ch03/`, `ch05/` — setup and run instructions, one folder per book chapter.
- `sources/` — the data-ingestion source files.
- `docker/` — shared infra (MongoDB replica-set config, `mongot` search config).
- `docker-compose.yml` — spins up MongoDB + mongot + Prefect server + a Prefect worker.
- `.mcp.json` — declares the `tree-memory` MCP server so the harness (and any other MCP client) can spawn it.
- `.env` — shared secrets and infra settings (see `.env.example`).
- `Makefile` — thin root that delegates per-app (`make memory-<t>` / `make harness-<t>`) and owns infra + aggregate targets.

## Questions and contributing

Open a [GitHub issue](https://github.com/iusztinpaul/building-agentic-systems/issues) for questions and bugs. To contribute, see [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

[Apache 2.0](LICENSE)
