# Deploying LLMs on Modal

This guide serves an open-weight LLM on Modal and sends the memory's LLM calls to it. It assumes Modal is set up, as shown in [Deploying embedding models on Modal](../ch05/03_bonus_modal_embeddings.md#1-set-up-modal).

## 1. Deploy and test

The model must have an entry under `modal.llm_models` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml):

```bash
make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-test MODEL=LiquidAI/LFM2.5-350M
```

## 2. Switch the memory from Gemini to Modal

Set `models.llm` in `default.yaml`. It takes effect only in the [`graphrag` mode](../ch09/01_switching_memory_modes.md), as `rag` calls no LLM:

```yaml
models:
  llm: {provider: modal, model: LiquidAI/LFM2.5-350M}
```

Stop the Docker worker, as it has neither the new config nor your Modal login. Then, serve the pipelines from your machine:

```bash
docker compose stop prefect-worker
make memory-serve-workflows
```

## 3. Stop it

You pay for the GPU while the model is up, so stop it:

```bash
make memory-deploy-model-stop MODEL=LiquidAI/LFM2.5-350M
```

The Modal gotchas at the end of [Deploying embedding models on Modal](../ch05/03_bonus_modal_embeddings.md) apply to LLMs too.

## Next steps

To operate AI systems in production, continue with [Chapter 12](../ch12/README.md).
