# Using embedding models from OpenRouter

Bonus guide for calling a hosted embedding model through [OpenRouter](https://openrouter.ai) instead of Voyage AI, from Chapter 5, section `5.2.3` of the book. It's the hosted alternative to [Deploying embedding models on Modal](03_bonus_modal_embeddings.md): no GPU to deploy or pay for while idle, but only the models OpenRouter serves. For your first run, we still recommend Voyage AI, as described in [Setting up the memory pipeline](01_setup_memory_pipeline.md).

Any embedding model from [OpenRouter's model list](https://openrouter.ai/models) works if it can output `1024` dimensions. These match the models of the Modal guide:

| Model | OpenRouter id | On Modal |
| :-- | :-- | :-- |
| Qwen3-Embedding-8B | `qwen/qwen3-embedding-8b` | [add one entry](03_bonus_modal_embeddings.md#adding-another-model) |
| voyage-4, which shares its embedding space with voyage-4-nano | `mongodb/voyage-4` | `voyageai/voyage-4-nano` |

OpenRouter doesn't serve `Qwen/Qwen3-Embedding-0.6B` or `voyageai/voyage-4-nano`.

## 1. Add the key

Create a key in [OpenRouter's settings](https://openrouter.ai/settings/keys), and add it to `.env`, and to `.env.prod` if you also run in the cloud:

```bash
OPENROUTER_API_KEY=your-openrouter-api-key
```

## 2. Switch the memory from Voyage to OpenRouter

Point the memory at the model in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml). Keep `dimensions` at `1024` for any model, so the vector index stays the same:

```yaml
models:
  search_embedding:
    provider: openrouter
    model: qwen/qwen3-embedding-8b
    dimensions: 1024
```

Rebuild the Docker worker, so it picks up the key and the new config. It ends with `Container tree-prefect-worker Started`:

```bash
docker compose up -d --build prefect-worker
```

Vectors from different models are not comparable, so reset and embed them again, as in step 3 of [Deploying embedding models on Modal](03_bonus_modal_embeddings.md#3-switch-the-memory-from-voyage-to-modal), from `make memory-reset-embeddings`.

To go back to Voyage, revert `default.yaml`, rebuild the worker, and reset and embed the chunks again.

## Next steps

To run the memory pipeline in the cloud, continue with [Deploying the memory pipeline to Prefect Cloud](05_optional_deploying_memory.md). To stay local, skip to [Running the MCP server](07_running_mcp_server.md).
