# Agent Engineering

[![CI](https://img.shields.io/github/actions/workflow/status/iusztinpaul/building-agentic-systems/ci.yml?branch=main&label=ci)](https://github.com/iusztinpaul/building-agentic-systems/actions)
[![License](https://img.shields.io/github/license/iusztinpaul/building-agentic-systems)](LICENSE)

This repository contains the code for building **Tree**, a personal assistant rooted in a knowledge-graph memory, and is the official code repository for the book *Agent Engineering* by Paul Iusztin and Maxime Labonne (Manning).

[Give this to your agent](#give-this-to-your-agent) · [Table of contents](#table-of-contents) · [Prerequisites](#prerequisites) · [Hardware requirements](#hardware-requirements) · [Repo layout](#repo-layout) · [Questions](#questions-feedback-and-contributing) · [Citation](#citation)

![Architecture of the system you build in the book: data ingestion, memory, harness, training, inference, and observability](assets/system_architecture.png)

*The system you build by the end of the book.*

> **The book is not released yet.** The cover, the link to the book at Manning, and the ISBN will be added here at release.

In *Agent Engineering*, you build Tree one chapter at a time. Tree has two halves, wired together by [MCP](https://modelcontextprotocol.io/):

- **Memory** ([`apps/memory/`](apps/memory)): a Python app that ingests your documents, turns them into memory, indexes it for hybrid search on MongoDB, and exposes it over a FastMCP server.
- **Harness** ([`apps/harness/`](apps/harness)): a minimal TypeScript agent (the `tree` CLI) that queries, explores, and writes to the memory in natural language.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in an empty folder or in your clone of this repository. It installs, sets up, and runs the code with you. Every chapter folder has its own prompt and a Quick start with the commands.

```text
Help me install, set up, and run the code of the book "Agent Engineering":
https://github.com/iusztinpaul/building-agentic-systems

1. Clone the repository if I am not already in it, and read README.md and AGENTS.md.
2. Follow setup/README.md step by step: check the prerequisites on my machine, tell me
   what is missing and how to install it, then run the installation and start the local
   Docker stack.
3. Ask me which chapter I am reading. Open that chapter's folder (chapters/ch01 to
   chapters/ch12), read its README.md, and run its Quick start with me. Then walk me
   through its guides in order.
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

> **Tip:** Start with [Base setup](setup/README.md), then follow the chapters in order. The full system is up only after you go through all of them.

Each chapter folder has a `README.md` with a Quick start, a prompt for your agent, then the guides, code, commands, and resources of the chapter. Guides marked Bonus are optional.

| Chapter | Guides | Full details |
| --- | --- | --- |
| Setup | [Base setup](setup/README.md) | [`setup/`](setup) |
| Chapter 1: Designing your personal assistant | No code | [`chapters/ch01/`](chapters/ch01) |
| Chapter 2: Ingesting your data | [Run the data pipeline](chapters/ch02/01_running_data_pipeline.md) | [`chapters/ch02/`](chapters/ch02) |
| Chapter 3: Running and deploying data pipelines | [Offline batch processing](chapters/ch03/01_offline_pipeline.md)<br>[Deploying MongoDB](chapters/ch03/02_deploying_mongodb.md)<br>[Deploying Prefect](chapters/ch03/03_deploying_prefect.md) | [`chapters/ch03/`](chapters/ch03) |
| Chapter 4: Agent design patterns | No code | [`chapters/ch04/`](chapters/ch04) |
| Chapter 5: Building your personal assistant with agentic RAG | [Setting up the memory pipeline](chapters/ch05/01_setup_memory_pipeline.md)<br>[Running the memory pipeline](chapters/ch05/02_running_memory_pipeline.md)<br>Bonus: [Deploying embedding models on Modal](chapters/ch05/03_bonus_deploying_embedding_models_on_modal.md)<br>[Deploying the memory pipeline to Prefect Cloud](chapters/ch05/04_deploy_memory_pipeline_to_prefect_cloud.md)<br>[Running the MCP server](chapters/ch05/05_running_mcp_server.md)<br>Bonus: [Running the MCP server from Pi](chapters/ch05/06_bonus_running_mcp_server_from_pi.md)<br>[Deploying the MCP server](chapters/ch05/07_deploying_mcp_server.md)<br>Bonus: [Searching and scraping the web from the CLI](chapters/ch05/08_bonus_searching_the_web.md) | [`chapters/ch05/`](chapters/ch05) |
| Chapter 6: Implementing your custom harness | [Running the harness](chapters/ch06/01_running_the_harness.md)<br>Bonus: [Configuring hooks](chapters/ch06/02_bonus_configuring_hooks.md) | [`chapters/ch06/`](chapters/ch06) |
| Chapter 7: Adding observability | Not released yet | [`chapters/ch07/`](chapters/ch07) |
| Chapter 8: Evaluating your personal assistant | Not released yet | [`chapters/ch08/`](chapters/ch08) |
| Chapter 9: Enhancing the personal assistant with a unified memory | [Switching memory modes](chapters/ch09/01_switching_memory_modes.md) | [`chapters/ch09/`](chapters/ch09) |
| Chapter 10: Training open-weight models | Not released yet | [`chapters/ch10/`](chapters/ch10) |
| Chapter 11: Deploying open-weight models | [Deploying LLMs on Modal](chapters/ch11/01_deploying_llms_on_modal.md) | [`chapters/ch11/`](chapters/ch11) |
| Chapter 12: Operating AI systems in production | Not released yet | [`chapters/ch12/`](chapters/ch12) |

### One system, not one folder per chapter

The code works as a whole. The book builds an end-to-end AI system made of multiple pipelines, modules, and layers, and splitting it into an isolated directory per chapter would defeat the purpose of learning how such a system fits together.

Instead, the code is organized into deep modules that run by themselves:

- While you read a chapter, you run only the modules of that chapter, even though the rest of the code sits next to them.
- The modules are separated logically and structurally, so they are easy to operate, run, navigate, and play with.
- At the same time, you see the whole system unfold as you progress through the book.

## Prerequisites

You need git, GNU Make, uv, and Docker. [Installing the tools](setup/01_installing_the_tools.md) has the steps for macOS, Linux, and Windows.

Everything runs locally on Docker, or in the cloud on MongoDB Atlas, Prefect Cloud, and FastMCP Gateway (formerly Prefect Horizon). The guides introduce each API key when a chapter needs it.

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

- `apps/memory/`: Python app (uv + Prefect + FastMCP).
- `apps/harness/`: TypeScript agent (Bun + Ink).
- `setup/`: the base setup, with a quickstart, the tools to install, and troubleshooting.
- `chapters/`: run instructions, one folder per book chapter (`ch01/` to `ch12/`).
- `sources/`: the data-ingestion source files.
- `docker/`: shared infra (MongoDB replica-set config, `mongot` search config).
- `docker-compose.yml`: spins up MongoDB + mongot + Prefect server + a Prefect worker.
- `.mcp.json`: declares the MCP servers: `tree-memory-local`, which the harness and Claude Code start on your machine, and `tree-memory`, the one you deploy.
- `.env`: shared secrets and infra settings (see `.env.example`).
- `Makefile`: thin root that delegates per-app (`make memory-<t>` / `make harness-<t>`) and owns infra + aggregate targets.

## Questions, feedback, and contributing

We welcome all feedback and questions about the book and the code:

- **Questions, ideas, and feedback:** post them in [GitHub Discussions](https://github.com/iusztinpaul/building-agentic-systems/discussions) or on the Manning forum (the link will be added here when the book gets its page).
- **Bugs in the code or the guides:** open a [GitHub issue](https://github.com/iusztinpaul/building-agentic-systems/issues/new/choose).

As this repository holds the code of a printed book, we can't accept contributions that extend the code of the chapters. They would make it drift from what readers see on the page. Fixes are welcome, and [`CONTRIBUTING.md`](CONTRIBUTING.md) explains how to send one.

## Citation

If you find the book or the code useful for your work, please cite it. The year, the ISBN, and the link will be added here and in [`CITATION.cff`](CITATION.cff) when the book is released.

```bibtex
@book{agent-engineering,
  author    = {Paul Iusztin and Maxime Labonne},
  title     = {Agent Engineering},
  publisher = {Manning},
  year      = {TBD},
  isbn      = {TBD},
  url       = {TBD},
  github    = {https://github.com/iusztinpaul/building-agentic-systems}
}
```

## License

[Apache 2.0](LICENSE)
