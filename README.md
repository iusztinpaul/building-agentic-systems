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

All the setup and run instructions live in [`guides/`](guides), numbered after the book's sections. Start with Local Setup.

| Guide | Read it when |
| --- | --- |
| [Local Setup](guides/0_0_0_local_setup.md) | you just cloned the repo: install, start the local Docker stack, run the first checks and the tests |
| [Run It First](guides/2_2_1_run_it_first.md) | you want a first run of the data pipeline, with no API keys |
| [Offline Batch Processing](guides/2_3_2_offline_pipeline.md) | you want to run the backfill or turn on the nightly cron |
| [Deploying MongoDB](guides/3_2_3_deploying_mongodb.md) | you want to switch between environments or create the MongoDB Atlas cluster |
| [Deploying Prefect](guides/3_3_1_deploying_prefect.md) | you want to deploy the pipelines to Prefect Cloud and keep them in sync through CD |
| [Setting Up the Memory Pipeline](guides/5_2_1_setup_memory_pipeline.md) | you want to build, visualize, and query the memory, from the CLI or the harness |
| [Deploying Embedding Models on Modal](guides/5_2_4_deploying_embedding_models_on_modal.md) | you want to host your own embedding model (coming soon) |
| [Deploying the Memory Pipeline to Prefect Cloud](guides/5_2_6_deploy_memory_pipeline_to_prefect_cloud.md) | you want to run the memory pipeline in the cloud (coming soon) |
| [Deploying the MCP Server](guides/5_4_4_deploying_mcp_server.md) | you want to deploy the MCP server to Prefect Horizon |

## Repo layout

This is a monorepo. Each app owns its own build files; cross-app concerns stay at the root.

- `apps/memory/` — Python app (uv + Prefect + FastMCP). Reference: [`apps/memory/README.md`](apps/memory/README.md) (configuration, every Prefect deployment, the MCP tool catalogue).
- `apps/harness/` — TypeScript agent (Bun + Ink). Reference: [`apps/harness/README.md`](apps/harness/README.md) (modes, tools, permissions, sub-agents, hooks, sessions).
- `guides/` — setup and run instructions.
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
