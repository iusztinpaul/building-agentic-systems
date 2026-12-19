# Using embedding models from OpenRouter

Bonus guide for calling a hosted embedding model through OpenRouter instead of using Voyage AI, from Chapter 5, section `5.2.3` of the book. For your first run, we still recommend Voyage AI, as described in [Setting up the memory pipeline](01_setup_memory_pipeline.md).

OpenRouter puts one API key in front of many providers, so there is nothing to deploy and nothing to pay for while idle. The examples use the same models as the rest of the chapter, so you can compare one model across providers. A dash means the provider doesn't serve it:

| Model | Voyage AI (default) | Modal | OpenRouter |
| :-- | :-- | :-- | :-- |
| voyage-4 | `voyage-4` | — | `mongodb/voyage-4` |
| voyage-4-nano | — | `voyageai/voyage-4-nano` | — |
| Qwen3-Embedding-0.6B | — | `Qwen/Qwen3-Embedding-0.6B` | — |
| Qwen3-Embedding-8B | — | `Qwen/Qwen3-Embedding-8B` | `qwen/qwen3-embedding-8b` |

`mongodb/voyage-4` is the default `voyage-4`, served through OpenRouter. Any other embedding model from [OpenRouter's model list](https://openrouter.ai/models) works if it can output `1024` dimensions.

## 1. Set up OpenRouter

Create an account at [OpenRouter](https://openrouter.ai/) and add a few dollars of credits, as embedding models are paid per token. Then, create an API key named `tree-openrouter` in [OpenRouter's settings](https://openrouter.ai/settings/keys) and copy it. OpenRouter shows it only once.

Add it to your `.env`, and to `.env.prod` if you also run in the cloud:

```bash
OPENROUTER_API_KEY=sk-or-...
```

## 2. Test the model

Embed one text with the Qwen model, asking for `1024` dimensions. For the Voyage model, use `mongodb/voyage-4` instead:

```bash
source .env && curl -s https://openrouter.ai/api/v1/embeddings \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "qwen/qwen3-embedding-8b", "input": ["hello"], "dimensions": 1024}' \
  | python3 -c "import json, sys; print(len(json.load(sys.stdin)['data'][0]['embedding']), 'dims')"
```

Expected output:

```text
1024 dims
```

## 3. Switch the memory from Voyage to OpenRouter

Point the memory at one of the models in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml). Keep `dimensions` at `1024` for any model, so the vector index stays the same:

```yaml
models:
  search_embedding:
    provider: openrouter
    model: qwen/qwen3-embedding-8b # or mongodb/voyage-4
    dimensions: 1024
```

If you set the `embedding-requests` limit to `3` for a free Voyage key in [guide 1](01_setup_memory_pipeline.md), raise it back to `2000`, as it throttles OpenRouter too.

Rebuild the Docker worker, so it picks up the key and the new config. It ends with `Container tree-prefect-worker Started`:

```bash
docker compose up -d --build prefect-worker
```

Vectors from different models are not comparable, so reset the ones created with Voyage. First, count them, without changing anything. The command ends with `Error 1` on purpose, as nothing was reset:

```bash
make memory-reset-embeddings
```

Expected output:

```text
Nothing written. Re-run with CONFIRM=yes to reset 274 row(s).
```

Remove them. It prints the same count, followed by `Next: make memory-run-indexing-pipeline`:

```bash
make memory-reset-embeddings CONFIRM=yes
```

Embed the chunks again, this time with the OpenRouter model:

```bash
make memory-run-indexing-pipeline
```

Expected output, where `embedded` matches the number of rows you reset:

```text
indexing: user_id=<user-id> embedded=274
Done. Flow completed successfully.
```

If you use the embedding map, cluster them again. It ends with `Done. Flow completed successfully.`:

```bash
make memory-run-clustering-pipeline
```

From here, everything from [Running the memory pipeline](02_running_memory_pipeline.md) works the same.

## 4. Go back to Voyage

Revert `default.yaml`, and rebuild the Docker worker with `docker compose up -d --build prefect-worker`. Then, reset and embed the chunks again, as above.

## Trying another model

Swap the model id in step 2 and run the test again. If it prints anything other than `1024 dims`, the model can't output the size of the vector index, so pick another one. Otherwise, use the same id in step 3.

## Next steps

To run the memory pipeline in the cloud, continue with [Deploying the memory pipeline to Prefect Cloud](05_optional_deploying_memory.md). To stay local, skip to [Running the MCP server](07_running_mcp_server.md).
