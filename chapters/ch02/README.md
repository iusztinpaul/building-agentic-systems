# Chapter 2: Ingesting your data

## Quick start

Ingest ten Substack articles into MongoDB. No API keys needed. It assumes you went through [Base setup](../../setup/README.md). If you stopped the local stack since, bring it back with `make local-start`.

```bash
make memory-run-data-pipeline SOURCE_FILE="sources/light.yaml"
make memory-check-db
```

Expected outcome: the run ends with `Done. Flow completed successfully.`, and the last command prints `tree.documents: 214 docs`. [Running the data pipeline](01_running_data_pipeline.md) goes through it step by step.

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 2 of the book "Agent Engineering".
Read docs/agents/guiding-readers.md, then follow it through chapters/ch02/README.md. At the
end, show me a few of the ingested documents in MongoDB and point me to the code under Code
that produced them.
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

- `make memory-run-data-pipeline`
- `make memory-check-db`

## Resources

### Learn more

- [arXiv monthly submissions](https://arxiv.org/stats/monthly_submissions): how fast arXiv grows
- [Streaming datasets](https://huggingface.co/docs/datasets/en/stream): reading a Hugging Face dataset in chunks
- [Gemini video understanding](https://ai.google.dev/gemini-api/docs/video-understanding): transcribing videos without captions
- [But what is a neural network?](https://www.youtube.com/watch?v=aircAruvnKk): the 3Blue1Brown video used in the cost example

### Tools and services

- [arXiv metadata snapshot](https://huggingface.co/datasets/librarian-bots/arxiv-metadata-snapshot): the Hugging Face dataset behind the arXiv source
- [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api): fetching YouTube captions in Python
- [Bright Data Web Scraper API](https://docs.brightdata.com/scraping-automation/web-data-apis/web-scraper-api/overview): the managed scraping service
- [MongoDB Shell and Compass](../../setup/03_optional_tools.md#browsing-the-database): inspecting your data
