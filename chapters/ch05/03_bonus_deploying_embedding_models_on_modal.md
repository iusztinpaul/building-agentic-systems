# Deploying embedding models on Modal

Guide on serving an open-weight embedding model on Modal as an alternative to Voyage AI, from Chapter 5, section `5.2.3` of the book.

For your first run, we still recommend Voyage AI, as described in [Setting up the memory pipeline](01_setup_memory_pipeline.md). Switch to Modal when you want to host the embedding model yourself, on your own GPU.

## Supported models

Every model is one entry under `modal.embedding_models` in [apps/memory/src/tree/config/default.yaml](../../apps/memory/src/tree/config/default.yaml). The repository ships with two:

| Model | Native dimensions |
| :-- | --: |
| `Qwen/Qwen3-Embedding-0.6B` | 1024 |
| `voyageai/voyage-4-nano` | 2048 |

Any other Hugging Face model works by [adding one entry](#adding-another-model), as we show for `Qwen/Qwen3-Embedding-8B`.

## 1. Set up Modal

Create an account at [Modal](https://modal.com/), whose free Starter plan includes [$30 of compute every month](https://modal.com/pricing), and log in the CLI, once:

```bash
uv --directory apps/memory run modal setup
```

Next, within Modal's dashboard, go to **Settings → Proxy tokens**, create a token named `tree-modal`, and add both halves to your `.env`:

```bash
MODAL_PROXY_TOKEN_ID=wk-...
MODAL_PROXY_TOKEN_SECRET=ws-...
```

A new token accepts no environment, so open it, go to **Environments**, and turn on `main` (or the environment you deploy to). Otherwise the deploy fails with *"The token must have access to this environment"*.

![Turning on the `main` environment for the `tree-modal` proxy token](assets/5_2_4_modal_proxy_token_environments.png)

The CLI login authorizes the deployment, while the proxy token authenticates every request to the model. For a gated or private Hugging Face model, also set `HF_TOKEN`.

## 2. Deploy the model

Serve the model on Modal:

```bash
make memory-deploy-model MODEL=Qwen/Qwen3-Embedding-0.6B
```

Or serve the model and test if everything works. The command below waits for it to boot, then checks its health, dimensions, ranking, and that it rejects requests without the token. It must end with `Smoke test passed`.

```bash
make memory-deploy-model-test MODEL=Qwen/Qwen3-Embedding-0.6B
```

The model scales to zero when idle, so the first request after a pause waits a few minutes for the GPU to boot. To stop it, and stop paying for it:

```bash
make memory-deploy-model-stop MODEL=Qwen/Qwen3-Embedding-0.6B
```

## 3. Switch the memory from Voyage to Modal

Point the memory at the deployed model in `default.yaml`:

```yaml
models:
  search_embedding:
    provider: modal
    model: Qwen/Qwen3-Embedding-0.6B
    dimensions: 1024
```

Keep `dimensions` at `1024`. A wider model, such as `voyage-4-nano`, is truncated to it, so the vector index stays the same.

The Prefect worker has to load the new config and reach Modal through your CLI login. Thus, stop the Docker worker and serve the deployments from your machine:

```bash
docker compose stop prefect-worker
make memory-serve-workflows
```

Vectors from different models are not comparable. If you already embedded your memory with Voyage, reset the vectors before indexing again:

Dry run only counts:

```bash
make memory-reset-embeddings
```

Actually remove the embeddings:

```bash
make memory-reset-embeddings CONFIRM=yes
```

Now run the pipeline as usual, as described in [Running the memory pipeline](02_running_memory_pipeline.md).

Compute a fresh memory:

```bash
make memory-run-pipeline SOURCE_FILE="sources/light.yaml"
```

After a reset, index the data:

```bash
make memory-run-indexing-pipeline
```

After a reset, run the clustering, if you use the embedding map:

```bash
make memory-run-clustering-pipeline
```

## Adding another model

Add an entry under `modal.embedding_models`, for example for `Qwen/Qwen3-Embedding-8B`:

```yaml
- repo_id: Qwen/Qwen3-Embedding-8B
  revision: <commit sha>   # from the model's Hugging Face page, Files → History
  native_dimensions: 4096
  matryoshka_dimensions: [1024]   # lets the client truncate to the 1024-d index
  query_prompt: "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:"
  document_prompt: ""
```

Then deploy and test it with the same commands from step 2. Modal has the 8B model in its own endpoint catalog, so it picks the GPU and the serving recipe for you. If `native_dimensions` is wrong, the smoke test fails and prints the right value.

<details>
<summary><strong>Modal gotchas</strong></summary>

**Every name we create starts with `tree-`.** The endpoint is `tree-<model>` and its app `ep-tree-<model>`. The stop command only touches these names, so anything else in your Modal workspace is safe. The deploy also refuses to overwrite a live endpoint with the same name, unless you pass `FORCE=yes`.

**Preview a deploy with `DRY_RUN=yes`.** `make memory-deploy-model MODEL=<repo_id> DRY_RUN=yes` prints the `modal` command it would run and exits without deploying anything.

**Force the serving path with `SERVING=endpoint|app`.** It applies to one command only and is never stored. A gated base model must be served with `SERVING=app`.

**A dedicated endpoint takes minutes to provision.** `Qwen/Qwen3-Embedding-0.6B` took 1m53s in our run. The test command waits for it, for up to 30 minutes.

**A cold model has `modal.warmup_deadline_s` to boot.** That is 600 seconds by default. A first deploy that downloads tens of GB of weights can take longer, so raise it for one command with `make memory-deploy-model-test MODEL=<repo_id> TREE_MODAL__WARMUP_DEADLINE_S=1200`.

**A warm model has `modal.request_timeout_s` to answer.** That is 300 seconds by default, with no retries. A timeout here is never a cold start.

**The first pipeline run warms the model.** A run whose model is on Modal waits for it before the first document, and fails with zero documents attempted if it never boots. The MCP server does not warm it, so the first search after an idle period waits for the boot.

**`401`, `403`, or `GatedRepoError` from `huggingface.co` means a gated model.** You find it in `modal app logs ep-tree-<model>`. Accept the license on the model's Hugging Face page, set `HF_TOKEN` in `.env`, and deploy again.

</details>

## How the deployment script works

The `make memory-deploy-model` command calls [apps/memory/scripts/modal_model.py](../../apps/memory/scripts/modal_model.py), which reads the model's entry from the YAML and first tries to deploy it through Modal's dedicated endpoints. If Modal supports the model, as it does for the Qwen3 embedding models, Modal picks the GPU, the inference engine, and its flags, and we write no serving code.

If Modal doesn't support the model, the script falls back to our own Modal app from [apps/memory/deploy/modal_vllm_embedding.py](../../apps/memory/deploy/modal_vllm_embedding.py), which serves any Hugging Face embedding model with vLLM. This is the path taken by `voyage-4-nano`. The script logs one `Routing ...` line that tells you which path it took and why.

The trade-off is control versus effort. The endpoints need only the model's name, but you get Modal's recipe as it is. The custom app works with any model, but you own the configuration: the GPU, the memory, the context length, and the vLLM flags the model needs, all set within its YAML entry. Either way, the memory talks to the model through the same interface, so nothing else changes. We cover open-weight models in depth later in the book.

## Next steps

To run the memory pipeline in the cloud, continue with [Deploying the memory pipeline to Prefect Cloud](04_deploy_memory_pipeline_to_prefect_cloud.md).
