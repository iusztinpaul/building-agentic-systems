# Building Agentic Systems

[![CI](https://img.shields.io/github/actions/workflow/status/iusztinpaul/building-agentic-systems/ci.yml?branch=main&label=ci)](https://github.com/iusztinpaul/building-agentic-systems/actions)
[![License](https://img.shields.io/github/license/iusztinpaul/building-agentic-systems)](LICENSE)

This repository contains the code for building **Tree**, a personal assistant rooted in a knowledge-graph memory, and is the official code repository for the book *Building Agentic Systems* by Paul Iusztin and Maxime Labonne (Manning).

[Guides](#guides) · [Prerequisites](#prerequisites) · [Repo layout](#repo-layout) · [Questions](#questions-and-contributing)

![Architecture of the system you build in the book: data ingestion, memory, harness, training, inference, and observability](assets/system_architecture.png)

*The system you build by the end of the book.*

> **The book is not released yet.** *Building Agentic Systems* is a working title. The cover, the link to the book at Manning, and the ISBN will be added here at release.

In *Building Agentic Systems*, you build Tree one chapter at a time. Tree has two halves, wired together by [MCP](https://modelcontextprotocol.io/):

- **Memory** ([`apps/memory/`](apps/memory)): a Python app that ingests your documents, turns them into memory, indexes it for hybrid search on MongoDB, and exposes it over a FastMCP server.
- **Harness** ([`apps/harness/`](apps/harness)): a minimal TypeScript agent (the `tree` CLI) that queries, explores, and writes to the memory in natural language.

The repository holds one evolving project, not a copy of the code per chapter.

## Guides

> **Tip:** Start with [Local Setup](setup/README.md). Every other guide assumes you went through it once.

Each chapter folder has a `README.md` that lists the guides, code, and commands of the chapter.

| Chapter | Guides | Main code |
| --- | --- | --- |
| [Setup](setup) | [Local Setup](setup/README.md) | [`docker-compose.yml`](docker-compose.yml), [`Makefile`](Makefile) |
| Chapter 1: Designing Your Personal Assistant | No code | |
| [Chapter 2: Ingesting Your Data](ch02) | [Run It First](ch02/01_run_it_first.md) | [`sources/`](sources), [`apps/memory/src/tree/data/`](apps/memory/src/tree/data) |
| [Chapter 3: Operating the Pipelines](ch03) | [Offline Batch Processing](ch03/01_offline_pipeline.md)<br>[Deploying MongoDB](ch03/02_deploying_mongodb.md)<br>[Deploying Prefect](ch03/03_deploying_prefect.md) | [`orchestrator.py`](apps/memory/src/tree/orchestrator.py), [`apps/memory/deploy/`](apps/memory/deploy) |
| Chapter 4: Agent Design Patterns | No code | |
| [Chapter 5: Building Your Personal Assistant With Agentic RAG](ch05) | [Setting Up the Memory Pipeline](ch05/01_setup_memory_pipeline.md)<br>[Deploying Embedding Models on Modal](ch05/02_deploying_embedding_models_on_modal.md)<br>[Deploying the Memory Pipeline to Prefect Cloud](ch05/03_deploy_memory_pipeline_to_prefect_cloud.md)<br>[Deploying the MCP Server](ch05/04_deploying_mcp_server.md) | [`apps/memory/src/tree/memory/`](apps/memory/src/tree/memory), [`apps/memory/src/tree/mcp/`](apps/memory/src/tree/mcp) |

## Prerequisites

You need Python 3.14+ with uv, Docker with Docker Compose, GNU Make, and direnv. The harness also needs Bun and a Google AI API key. [Local Setup](setup/README.md#prerequisites) has the full list and the installation steps.

Everything runs locally on Docker, or in the cloud on MongoDB Atlas, Prefect Cloud, and Prefect Horizon. The guides introduce each API key when a chapter needs it.

## Repo layout

This is a monorepo. Each app owns its own build files; cross-app concerns stay at the root.

- `apps/memory/`: Python app (uv + Prefect + FastMCP). Reference: [`apps/memory/README.md`](apps/memory/README.md) (configuration, every Prefect deployment, the MCP tool catalogue).
- `apps/harness/`: TypeScript agent (Bun + Ink). Reference: [`apps/harness/README.md`](apps/harness/README.md) (modes, tools, permissions, sub-agents, hooks, sessions).
- `setup/`, `ch02/`, `ch03/`, `ch05/`: setup and run instructions, one folder per book chapter.
- `sources/`: the data-ingestion source files.
- `docker/`: shared infra (MongoDB replica-set config, `mongot` search config).
- `docker-compose.yml`: spins up MongoDB + mongot + Prefect server + a Prefect worker.
- `.mcp.json`: declares the `tree-memory` MCP server so the harness (and any other MCP client) can spawn it.
- `.env`: shared secrets and infra settings (see `.env.example`).
- `Makefile`: thin root that delegates per-app (`make memory-<t>` / `make harness-<t>`) and owns infra + aggregate targets.

## Questions and contributing

Open a [GitHub issue](https://github.com/iusztinpaul/building-agentic-systems/issues) for questions and bugs. To contribute, see [`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

[Apache 2.0](LICENSE)
