# Chapter 2: Ingesting your data

## Quick start

Ingest ten Substack articles into MongoDB on the local Docker stack. No API keys needed. It assumes you went through [Local setup](../../setup/README.md).

```bash
make env-local
make local-start
make memory-signup USER_IDENTIFIER=you@example.com   # use your own email
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
make memory-check-db
```

Expected outcome: the run ends with `Done. Flow completed successfully.`, and the last command prints `tree.documents: 214 docs`. [Running the data pipeline](01_running_data_pipeline.md) goes through it step by step.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 2, "Ingesting your data", of the book "Agent Engineering".

1. Read README.md, AGENTS.md, and chapters/ch02/README.md.
2. Check that the local setup from setup/README.md is done on my machine. If it is not,
   take me through it first.
3. Run the Quick start of chapters/ch02/README.md with me, then walk me through the chapter's
   guides in order. Ask before starting a guide marked Bonus.
4. After the run, show me the ingested documents in MongoDB and point me to the code
   listed under Code that produced them.
5. Before each command, tell me in one sentence what it does. After it, check that it
   worked before moving on.
6. When a step needs an API key or an account, stop and tell me where to get it and which
   variable to set in .env. Never ask me to paste a secret into the chat, and never print
   the contents of .env.
7. Use the local environment (make env-local). Ask before any step that deploys to the
   cloud or costs money.
```

## Guides

1. [Running the data pipeline](01_running_data_pipeline.md), section 2.2

## Code

- [`sources/`](../../sources): the source configs the data pipeline reads
- [`apps/memory/src/tree/entities/documents.py`](../../apps/memory/src/tree/entities/documents.py): the document model
- [`apps/memory/src/tree/data/`](../../apps/memory/src/tree/data): the per-source pipelines and the coordinator
- [`apps/memory/src/tree/config/default.yaml`](../../apps/memory/src/tree/config/default.yaml): the app config

## Commands

The guides give the arguments each target needs.

- `make local-start`
- `make memory-signup`
- `make memory-run-data-pipeline`
- `make memory-check-db`

## Resources

- [arXiv metadata snapshot](https://huggingface.co/datasets/librarian-bots/arxiv-metadata-snapshot): the Hugging Face dataset behind the arXiv source
- [arXiv monthly submissions](https://arxiv.org/stats/monthly_submissions): how fast arXiv grows
- [Streaming datasets](https://huggingface.co/docs/datasets/en/stream): reading a Hugging Face dataset in chunks
- [Prefect work pools](https://docs.prefect.io/v3/concepts/work-pools): how Prefect queues and runs work
- [MongoDB Shell](https://www.mongodb.com/try/download/shell): the `mongosh` CLI
- [MongoDB Compass](https://www.mongodb.com/try/download/compass): the GUI for inspecting your data
- [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api): fetching YouTube captions in Python
- [Bright Data Web Scraper API](https://docs.brightdata.com/scraping-automation/web-data-apis/web-scraper-api/overview): the managed scraping service
- [Gemini video understanding](https://ai.google.dev/gemini-api/docs/video-understanding): transcribing videos without captions
- [But what is a neural network?](https://www.youtube.com/watch?v=aircAruvnKk): the 3Blue1Brown video used in the cost example
