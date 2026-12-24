# Agent Engineering

[![CI](https://img.shields.io/github/actions/workflow/status/iusztinpaul/learn-agent-engineering/ci.yml?branch=main&label=ci)](https://github.com/iusztinpaul/learn-agent-engineering/actions)
[![Linux](https://img.shields.io/badge/Linux-supported-brightgreen)](setup/01_installing_the_tools.md#linux-ubuntu-or-debian)
[![macOS](https://img.shields.io/badge/macOS-supported-brightgreen)](setup/01_installing_the_tools.md#macos)
[![Windows (WSL2)](https://img.shields.io/badge/Windows_(WSL2)-supported-brightgreen)](setup/01_installing_the_tools.md#windows)
[![License](https://img.shields.io/github/license/iusztinpaul/learn-agent-engineering)](LICENSE)

This is the official code repository for the book *Agent Engineering: Patterns for Operational Success* by Paul Iusztin and Maxime Labonne (Manning). It contains the code for building **Tree**, a personal assistant rooted in a knowledge-graph memory.

[Learn with your agent](#learn-with-your-agent) · [Table of contents](#table-of-contents) · [Prerequisites](#prerequisites) · [Hardware requirements](#hardware-requirements) · [Costs](#costs) · [Repo layout](#repo-layout) · [Questions](#questions-feedback-and-contributing) · [Citation](#citation)

> **The book is not released yet.** The cover, the link to the book at Manning, and the ISBN will be added here at release.

In *Agent Engineering*, you build Tree one chapter at a time. Tree has two halves, connected over [MCP](https://modelcontextprotocol.io/):

- **Memory** ([`apps/memory/`](apps/memory)): a Python app that ingests your documents, turns them into memory, indexes it for hybrid search on MongoDB, and exposes it over an MCP server.
- **Harness** ([`apps/harness/`](apps/harness)): a minimal TypeScript agent (the `tree` CLI) that queries, explores, and writes to the memory in natural language.

![Architecture of the system you build in the book: data ingestion, memory, harness, training, inference, and observability](assets/system_architecture.png)

*The system you build by the end of the book.*

## Learn with your agent

Open a coding agent, such as Claude Code or Codex, in your clone of this repository. Give it this prompt:

```text
Teach me.
```

The agent loads the [`teach-me`](.agents/skills/teach-me/SKILL.md) skill and becomes your teacher. It finds where you are in the book and shows you each chapter on an animated map of the system. Then it goes through the setup and the guides with you, and pauses for your questions.

- To pick up where you left off, give it the same prompt.
- To jump to a chapter, say `Teach me from Chapter 5`.
- To only install and run the code, without the teaching, say `Teach me in setup mode`.

If your agent doesn't load skills from `.agents/skills/`, ask it to read and follow [`.agents/skills/teach-me/SKILL.md`](.agents/skills/teach-me/SKILL.md).

## The mental model

![How the system grows from Chapter 1 to Chapter 12, each chapter adding its part to the architecture](assets/journey_so_far.gif)

*The system you build, chapter by chapter.*

To step through the chapters yourself, open [`assets/journey/map.html`](assets/journey/map.html) from your clone in your browser.

### One system, not one folder per chapter

The book teaches how the pipelines, modules, and layers of an AI system fit together. An isolated folder per chapter would hide that, so the code is one system.

Each module still runs by itself. While you read a chapter, you run only the modules of that chapter, even though the rest of the code sits next to them.

## Table of contents

> **Tip:** Start with [Base setup](setup/README.md), then follow the chapters in order. The full system is up only after you go through all of them.

To learn how to get the most out of this book, see [Chapter 1](chapters/ch01).

If something fails, see [Troubleshooting](setup/04_troubleshooting.md).

| Module | Guides |
| --- | --- |
| Base setup | [`setup/`](setup) |
| Chapter 1: Designing your personal assistant | [`chapters/ch01/`](chapters/ch01) |
| Chapter 2: Ingesting your data | [`chapters/ch02/`](chapters/ch02) |
| Chapter 3: Running and deploying data pipelines | [`chapters/ch03/`](chapters/ch03) |
| Chapter 4: Agent design patterns | [`chapters/ch04/`](chapters/ch04) |
| Chapter 5: Building your personal assistant with agentic RAG | [`chapters/ch05/`](chapters/ch05) |
| Chapter 6: Implementing your custom harness | [`chapters/ch06/`](chapters/ch06) |
| Chapter 7: Adding observability | [`chapters/ch07/`](chapters/ch07) |
| Chapter 8: Evaluating your personal assistant | [`chapters/ch08/`](chapters/ch08) |
| Chapter 9: Enhancing the personal assistant with a unified memory | [`chapters/ch09/`](chapters/ch09) |
| Chapter 10: Training open-weight models | [`chapters/ch10/`](chapters/ch10) |
| Chapter 11: Deploying open-weight models | [`chapters/ch11/`](chapters/ch11) |
| Chapter 12: Operating AI systems in production | [`chapters/ch12/`](chapters/ch12) |

## Prerequisites

You need to be comfortable with Python, including `async` code, as most of the code is written in it.

It helps, but is not required, to have:

- Called an LLM through an API, such as Gemini or Claude.
- Run commands in a terminal and used Docker. The guides give you every command.
- Read some TypeScript, as the harness from Chapter 6 is written in it.

For the tools to install, see [Base setup](setup/README.md).

## Hardware requirements

The code runs on a laptop, with no GPU. We tested it on a MacBook Pro (Apple M2 Max, 32 GB of RAM), where the idle local stack uses about 3 GB of RAM.

The LLMs and the embedding models run behind APIs:

| API | Used for |
| --- | --- |
| [Voyage AI](https://www.voyageai.com/) | The embedding model |
| [Gemini](https://ai.google.dev/) | The LLM of the memory layer and the harness |
| [Modal](https://modal.com/) | Hosting open-source models yourself |
| [OpenRouter](https://openrouter.ai/) | Using open-source models directly, without hosting them |

## Costs

The embedding model is the only paid API the memory pipeline calls at scale. The full backfill (~10,000 documents) embeds ~3M tokens:

| Embedding provider | Free tier | What it means for Tree |
| :-- | :-- | :-- |
| Voyage, no payment method | 200M tokens per model, at 3 requests and 10K tokens per minute | Full backfill in ~5 hours. Set `embedding_rpm: 3` |
| Voyage, payment method added (Tier 1) | The same 200M tokens, at 2,000 requests and 8M tokens per minute | Full backfill in ~10 minutes, still free. The default `embedding_rpm: 2000` |
| [Modal](chapters/ch05/03_bonus_modal_embeddings.md) | $30 of compute every month, automatically | Per hour a model runs: `voyage-4-nano` and Qwen3 Embedding 0.6B on an A10G, $0.99 (~30 hours free), Qwen3 Embedding 8B on an H100, $4.29 (~7 hours free) |
| [OpenRouter](chapters/ch05/04_bonus_openrouter_embeddings.md) | None for the models we use. Only `:free` variants, such as `nvidia/nemotron-3.5-embed-8b:free`, at 20 requests per minute and 50 per day | Full backfill costs ~$0.03 with `qwen/qwen3-embedding-8b` ($0.01 per 1M tokens) and ~$0.18 with `mongodb/voyage-4` ($0.06 per 1M tokens) |

To set up your key and its rate limit, see [Setting up the memory pipeline](chapters/ch05/01_setup_memory_pipeline.md).

## Repo layout

```text
learn-agent-engineering/
├── apps/
│   ├── harness/   The agent, in TypeScript
│   └── memory/    The data pipelines, the memory, and the MCP server, in Python
├── chapters/      The guides, one folder per book chapter
├── data/          Sample notes to ingest into your memory
├── docker/        Config files of the local database and its search engine
├── docs/          Instructions for coding agents and development notes
├── scripts/       Helper scripts, such as the one behind `make check-setup`
├── setup/         The base setup, where you start
└── sources/       Lists of sources the data pipelines ingest
```

## Questions, feedback, and contributing

We welcome feedback on the book and the code:

- **Questions, ideas, and feedback:** post them in [GitHub Discussions](https://github.com/iusztinpaul/learn-agent-engineering/discussions) or on the Manning forum (the link will be added here when the book gets its page).
- **Bugs in the code or the guides:** open a [GitHub issue](https://github.com/iusztinpaul/learn-agent-engineering/issues/new/choose).

As this repository holds the code of a printed book, we can't accept contributions that extend the code of the chapters. They would make it drift from what readers see on the page. Fixes are welcome, and [`CONTRIBUTING.md`](CONTRIBUTING.md) explains how to send one.

## Citation

If you find the book or the code useful for your work, please cite it. The year, the ISBN, and the link will be added here and in [`CITATION.cff`](CITATION.cff) when the book is released.

```bibtex
@book{agent-engineering,
  author    = {Paul Iusztin and Maxime Labonne},
  title     = {Agent Engineering: Patterns for Operational Success},
  publisher = {Manning},
  year      = {TBD},
  isbn      = {TBD},
  url       = {TBD},
  github    = {https://github.com/iusztinpaul/learn-agent-engineering}
}
```

## License

[Apache 2.0](LICENSE)
