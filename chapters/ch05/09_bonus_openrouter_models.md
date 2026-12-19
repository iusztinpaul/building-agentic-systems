# Using OpenRouter models

A bonus guide for running the embedding and extraction models through [OpenRouter](https://openrouter.ai), one API key in front of many providers. Voyage and Gemini stay the defaults, and batching, rate-limit retries and caching work the same.

## 1. Add the key

Create a key in [OpenRouter's settings](https://openrouter.ai/settings/keys), and add it to `.env`, and to `.env.prod` if you also run in the cloud:

```bash
OPENROUTER_API_KEY=your-openrouter-api-key
```

## 2. Point the models at OpenRouter

Set `provider: openrouter` on any block under `models` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml), with an OpenRouter model id. Keep the search embedding at `1024` dimensions, so the vector index stays the same. The examples use the hosted counterparts of the two families from [Deploying embedding models on Modal](03_bonus_modal_embeddings.md), so you can compare both approaches: `qwen/qwen3-embedding-4b` for `Qwen/Qwen3-Embedding-0.6B`, and `mongodb/voyage-4` for `voyageai/voyage-4-nano`, which share an embedding space. OpenRouter doesn't serve the two small models themselves:

```yaml
models:
  llm:
    provider: openrouter
    model: google/gemini-4-hydrogen
  resolution_embedding:
    provider: openrouter
    model: mongodb/voyage-4
    dimensions: 1024
  search_embedding:
    provider: openrouter
    model: qwen/qwen3-embedding-4b
    dimensions: 1024
```

Rebuild the worker, so it picks up the key and the new config. It ends with `Container tree-prefect-worker Started`:

```bash
docker compose up -d --build prefect-worker
```

## 3. Embed the memory again

Changing `search_embedding` makes the stored vectors incomparable with new ones, so reset and embed them again, as in step 3 of [Deploying embedding models on Modal](03_bonus_modal_embeddings.md#3-switch-the-memory-from-voyage-to-modal), from `make memory-reset-embeddings`. Changing only `llm` or `resolution_embedding` needs no reset.

To go back, revert `default.yaml`, rebuild the worker, and reset the embeddings again.
