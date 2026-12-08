# Building Agentic Systems

[![CI](https://img.shields.io/github/actions/workflow/status/iusztinpaul/building-agentic-systems/ci.yml?branch=main&label=ci)](https://github.com/iusztinpaul/building-agentic-systems/actions)
[![License](https://img.shields.io/github/license/iusztinpaul/building-agentic-systems)](LICENSE)

This repository contains the code for building **Tree**, a personal assistant rooted in a knowledge-graph memory, and is the official code repository for the book *Building Agentic Systems* by Paul Iusztin and Maxime Labonne (Manning).

[Quick start](#quick-start) · [Give this to your agent](#give-this-to-your-agent) · [Table of contents](#table-of-contents) · [Prerequisites](#prerequisites) · [Hardware requirements](#hardware-requirements) · [Repo layout](#repo-layout) · [Questions](#questions-feedback-and-contributing) · [Citation](#citation)

![Architecture of the system you build in the book: data ingestion, memory, harness, training, inference, and observability](assets/system_architecture.png)

*The system you build by the end of the book.*

> **The book is not released yet.** *Building Agentic Systems* is a working title. The cover, the link to the book at Manning, and the ISBN will be added here at release.

In *Building Agentic Systems*, you build Tree one chapter at a time. Tree has two halves, wired together by [MCP](https://modelcontextprotocol.io/):

- **Memory** ([`apps/memory/`](apps/memory)): a Python app that ingests your documents, turns them into memory, indexes it for hybrid search on MongoDB, and exposes it over a FastMCP server.
- **Harness** ([`apps/harness/`](apps/harness)): a minimal TypeScript agent (the `tree` CLI) that queries, explores, and writes to the memory in natural language.

## Quick start

Clone the repository, start the local Docker stack, and ingest ten articles into MongoDB. No API keys needed. You need the [prerequisites](#prerequisites) installed.

```bash
git clone https://github.com/iusztinpaul/building-agentic-systems.git && cd building-agentic-systems
cp .env.example .env
make memory-build
direnv allow
make env-local
make local-start
make memory-signup USER_IDENTIFIER=you@example.com   # use your own email
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
make memory-check-db
```

[Local Setup](setup/README.md) explains each step, and every chapter folder has its own Quick start.

## Give this to your agent

Prefer to be guided? Copy this prompt into a coding agent, such as Claude Code or Codex, opened in an empty folder or in your clone of this repository.

```text
Help me install, set up, and run the code of the book "Building Agentic Systems":
https://github.com/iusztinpaul/building-agentic-systems

1. Clone the repository if I am not already in it, and read README.md and AGENTS.md.
2. Follow setup/README.md step by step: check the prerequisites on my machine, tell me
   what is missing and how to install it, then run the installation and start the local
   Docker stack.
3. Ask me which chapter I am reading. Open that chapter's folder (ch01 to ch12), read its
   README.md, and run its Quick start with me. Then walk me through its guides in order.
4. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
5. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
6. Use the local environment (make env-local). Do not deploy anything to the cloud or
   spend money unless I ask for it.
7. If something fails, read the error, check the guide again, and fix the cause before
   retrying.
```

## Table of contents

> **Tip:** Start with [Local Setup](setup/README.md). Every other guide assumes you went through it once.

Each chapter folder has a `README.md` with a Quick start, then the guides, code, commands, and resources of the chapter. Guides marked Bonus are optional.

| Chapter | Guides | Full details |
| --- | --- | --- |
| Setup | [Local Setup](setup/README.md) | [`setup/`](setup) |
| Chapter 1: Designing Your Personal Assistant | No code | [`ch01/`](ch01) |
| Chapter 2: Ingesting Your Data | [Run It First](ch02/01_run_it_first.md) | [`ch02/`](ch02) |
| Chapter 3: Operating the Pipelines | [Offline Batch Processing](ch03/01_offline_pipeline.md)<br>[Deploying MongoDB](ch03/02_deploying_mongodb.md)<br>[Deploying Prefect](ch03/03_deploying_prefect.md) | [`ch03/`](ch03) |
| Chapter 4: Agent Design Patterns | No code | [`ch04/`](ch04) |
| Chapter 5: Building Your Personal Assistant With Agentic RAG | [Setting Up the Memory Pipeline](ch05/01_setup_memory_pipeline.md)<br>Bonus: [Deploying Embedding Models on Modal](ch05/02_bonus_deploying_embedding_models_on_modal.md)<br>[Deploying the Memory Pipeline to Prefect Cloud](ch05/03_deploy_memory_pipeline_to_prefect_cloud.md)<br>[Deploying the MCP Server](ch05/04_deploying_mcp_server.md) | [`ch05/`](ch05) |
| Chapter 6: Implementing Your Custom Harness | Not released yet | [`ch06/`](ch06) |
| Chapter 7: Adding Observability | Not released yet | [`ch07/`](ch07) |
| Chapter 8: Evaluating Your Personal Assistant | Not released yet | [`ch08/`](ch08) |
| Chapter 9: Enhancing the Personal Assistant with a Unified Memory | Not released yet | [`ch09/`](ch09) |
| Chapter 10: Training Open-Weight Models | Not released yet | [`ch10/`](ch10) |
| Chapter 11: Deploying Open-Weight Models | Not released yet | [`ch11/`](ch11) |
| Chapter 12: Operating AI Systems in Production | Not released yet | [`ch12/`](ch12) |

### One system, not one folder per chapter

The code works as a whole. The book builds an end-to-end AI system made of multiple pipelines, modules, and layers, and splitting it into an isolated directory per chapter would defeat the purpose of learning how such a system fits together.

Instead, the code is organized into deep modules that run by themselves:

- While you read a chapter, you run only the modules of that chapter, even though the rest of the code sits next to them.
- The modules are separated logically and structurally, so they are easy to operate, run, navigate, and play with.
- At the same time, you see the whole system unfold as you progress through the book.

## Prerequisites

You need Python 3.14+ with uv, Docker with Docker Compose, GNU Make, and direnv. The harness also needs Bun. [Local Setup](setup/README.md#prerequisites) has the full list and the installation steps.

Everything runs locally on Docker, or in the cloud on MongoDB Atlas, Prefect Cloud, and Prefect Horizon. The guides introduce each API key when a chapter needs it.

## Hardware requirements

The code runs on a conventional laptop, with no GPU. The heavy computation, the LLMs and the embedding models, runs behind APIs:

| API | Used for |
| --- | --- |
| [Voyage AI](https://www.voyageai.com/) | The embedding model |
| [Gemini](https://ai.google.dev/) | The LLM of the memory layer |
| [Claude](https://www.anthropic.com/api) | The LLM of the harness |
| [Modal](https://modal.com/) | Hosting open-source models yourself |
| [OpenRouter](https://openrouter.ai/) | Using open-source models directly, without hosting them |

> **Note:** The Claude and OpenRouter integrations are not in the code yet. Until they land, the harness runs on Gemini with the same `GOOGLE_API_KEY` as the memory layer.

## Repo layout

This is a monorepo. Each app owns its own build files; cross-app concerns stay at the root.

- `apps/memory/`: Python app (uv + Prefect + FastMCP). Reference: [`apps/memory/README.md`](apps/memory/README.md) (configuration, every Prefect deployment, the MCP tool catalogue).
- `apps/harness/`: TypeScript agent (Bun + Ink). Reference: [`apps/harness/README.md`](apps/harness/README.md) (modes, tools, permissions, sub-agents, hooks, sessions).
- `setup/`, `ch01/` to `ch12/`: setup and run instructions, one folder per book chapter.
- `sources/`: the data-ingestion source files.
- `docker/`: shared infra (MongoDB replica-set config, `mongot` search config).
- `docker-compose.yml`: spins up MongoDB + mongot + Prefect server + a Prefect worker.
- `.mcp.json`: declares the `tree-memory` MCP server so the harness (and any other MCP client) can spawn it.
- `.env`: shared secrets and infra settings (see `.env.example`).
- `Makefile`: thin root that delegates per-app (`make memory-<t>` / `make harness-<t>`) and owns infra + aggregate targets.

## Questions, feedback, and contributing

Open a [GitHub issue](https://github.com/iusztinpaul/building-agentic-systems/issues) for questions, feedback, and bugs. To contribute, see [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Citation

The citation will be added here when the book is released.

```bibtex
@book{building-agentic-systems,
  author    = {Paul Iusztin and Maxime Labonne},
  title     = {Building Agentic Systems},
  publisher = {Manning},
  year      = {TBD},
  isbn      = {TBD},
  url       = {TBD},
  github    = {https://github.com/iusztinpaul/building-agentic-systems}
}
```

## License

[Apache 2.0](LICENSE)
