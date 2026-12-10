# Deploying LLMs on Modal

The guide for Chapter 11 on serving an open-weight LLM on Modal and sending the memory's LLM calls to it. It assumes Modal is set up, as shown in [Deploying Embedding Models on Modal](../ch05/02_bonus_deploying_embedding_models_on_modal.md#1-set-up-modal).

## 1. Deploy and Test

The commands are the ones that serve embedding models. The model must have an entry under `modal.llm_models` in [`default.yaml`](../../apps/memory/src/tree/config/default.yaml):

```bash
make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-test MODEL=LiquidAI/LFM2.5-350M
```

## 2. Switch the Memory From Gemini to Modal

Set `models.llm` in `default.yaml`, so every LLM call of the memory goes to your server:

```yaml
models:
  llm: {provider: modal, model: LiquidAI/LFM2.5-350M}
```

## 3. Stop It

A GPU bills while the model is up:

```bash
make memory-deploy-model-stop MODEL=LiquidAI/LFM2.5-350M
```

The Modal gotchas at the end of [Deploying Embedding Models on Modal](../ch05/02_bonus_deploying_embedding_models_on_modal.md) apply to LLMs too.
