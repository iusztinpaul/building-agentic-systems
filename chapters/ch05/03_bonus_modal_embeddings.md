# Deploying embedding models on Modal

This bonus guide follows section `5.2.3` of the book. For your first run, we still recommend Voyage AI, as described in [Setting up the memory pipeline](01_setup_memory_pipeline.md).

These models are ready to use. You can compare the same model across providers, and a dash means that the provider doesn't serve it. For any other Hugging Face model, [add one entry](#adding-another-model):

| Model | Voyage AI (default) | Modal | OpenRouter |
| :-- | :-- | :-- | :-- |
| voyage-4 | `voyage-4` | — | `mongodb/voyage-4` |
| voyage-4-nano | — | `voyageai/voyage-4-nano` | — |
| Qwen3-Embedding-0.6B | — | `Qwen/Qwen3-Embedding-0.6B` | — |
| Qwen3-Embedding-8B | — | `Qwen/Qwen3-Embedding-8B` | `qwen/qwen3-embedding-8b` |

## 1. Set up Modal

Create an account at [Modal](https://modal.com/). Its free plan includes monthly compute credits, listed under [Costs](../../README.md#costs). Then, install its CLI, together with the rest of the memory app:

```bash
make memory-build
```

Log in, which opens your browser:

```bash
uv --directory apps/memory run modal setup
```

In Modal's dashboard, go to **Settings → Proxy tokens** and create a token named `tree-modal`. Open it, go to **Environments**, and turn on `main`. Otherwise, the deploy fails with *"The token must have access to this environment"*.

![Turning on the `main` environment for the `tree-modal` proxy token](assets/5_2_4_modal_proxy_token_environments.png)

Add both halves of the token to your `.env`:

```bash
MODAL_PROXY_TOKEN_ID=wk-...
MODAL_PROXY_TOKEN_SECRET=ws-...
```

## 2. Deploy the model

```bash
make memory-deploy-model MODEL=Qwen/Qwen3-Embedding-0.6B
```

Expected output, at the end:

```text
Routing Qwen/Qwen3-Embedding-0.6B: Modal accepted it → Dedicated endpoint tree-qwen3-embedding-0-6b
Endpoint tree-qwen3-embedding-0-6b is provisioning — Modal returns before it is live (minutes).
```

Test it. The command waits until the model is live, which took between 2 and 8 minutes in our runs:

```bash
make memory-deploy-model-test MODEL=Qwen/Qwen3-Embedding-0.6B
```

Expected output, at the end:

```text
3 embeddings, 1024 dims
sanity: cos(query, relevant)=0.78 > cos(query, unrelated)=0.09
unauthenticated health -> 401
Smoke test passed
```

The model scales to zero when idle, so the first request after a pause can wait a few minutes for the GPU.

## 3. Switch the memory from Voyage to Modal

Point the memory at the model in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml). Keep `dimensions` at `1024` for any model, as the vector index has this size:

```yaml
models:
  search_embedding:
    provider: modal
    model: Qwen/Qwen3-Embedding-0.6B
    dimensions: 1024
```

If you set the `embedding-requests` limit to `3` for a free Voyage key, [raise it back to `2000`](01_setup_memory_pipeline.md#3-recommended-add-a-payment-method), as it throttles Modal too.

Stop the Docker worker, as it has neither the new config nor your Modal login. It ends with `Container tree-prefect-worker Stopped`:

```bash
docker compose stop prefect-worker
```

Serve the pipelines from your machine instead. Keep it running and continue in a second terminal:

```bash
make memory-serve-workflows
```

Expected outcome: it prints a table with the four deployments.

### Reset and embed the chunks again

Vectors from different models are not comparable, so reset the old ones whenever you switch models. First, count them. This dry run ends with `Error 1` on purpose:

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

Embed the chunks again, with the new model:

```bash
make memory-run-indexing-pipeline
```

Expected output, where `embedded` matches the number of rows you reset:

```text
indexing: user_id=<user-id> embedded=274
Done. Flow completed successfully.
```

If you use the embedding map, cluster them again. The run ends with `Done. Flow completed successfully.`:

```bash
make memory-run-clustering-pipeline
```

Everything from [Running the memory pipeline](02_running_memory_pipeline.md) then works the same.

## 4. Stop the model

Stop the model, so you stop paying for it:

```bash
make memory-deploy-model-stop MODEL=Qwen/Qwen3-Embedding-0.6B
```

Expected output:

```text
✓ Stopped Endpoint 'tree-qwen3-embedding-0-6b' in environment 'main'
```

To go back to Voyage, revert `default.yaml`, stop `make memory-serve-workflows`, and start the Docker worker again with `docker compose up -d --build prefect-worker`. Then, [reset and embed the chunks again](#reset-and-embed-the-chunks-again).

## Adding another model

Add an entry under `modal.embedding_models` in `default.yaml`, for example for `Qwen/Qwen3-Embedding-4B`:

```yaml
- repo_id: Qwen/Qwen3-Embedding-4B
  revision: <commit sha>   # from the model's Hugging Face page, Files → History
  native_dimensions: 2560
  matryoshka_dimensions: [1024]   # lets the client truncate to the 1024-d index
  query_prompt: "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:"
  document_prompt: ""
```

Then, deploy and test it as in [step 2](#2-deploy-the-model). If `native_dimensions` is wrong, the test fails and prints the right value.

If the `Routing ...` line names the `vLLM App`, Modal doesn't pick the GPU and the serving engine for you. Set the GPU and the vLLM flags in the YAML entry, as in the one of `voyageai/voyage-4-nano`.

<details>
<summary><strong>Modal gotchas</strong></summary>

**Preview a deploy with `DRY_RUN=yes`.** It only prints the `modal` command.

**Redeploy a live model with `FORCE=yes`.** Otherwise, the deploy refuses to overwrite it.

**A large model can need more than 10 minutes to boot the first time.** Raise the limit with `make memory-deploy-model-test MODEL=<repo_id> TREE_MODAL__WARMUP_DEADLINE_S=1200`.

**`401`, `403`, or `GatedRepoError` from `huggingface.co` means a gated model.** Accept its license on Hugging Face, set `HF_TOKEN` in `.env`, and deploy the model again with `SERVING=app`.

</details>

## Next steps

To run the memory pipeline in the cloud, continue with [Deploying the memory pipeline to Prefect Cloud](05_optional_deploying_memory.md). To stay local, skip to [Running the MCP server](07_running_mcp_server.md).
