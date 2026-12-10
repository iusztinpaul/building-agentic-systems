# Chapter 11: Deploying Open-Weight Models

## Quick start

Serve a small open-weight LLM on Modal, test it, and stop it. It needs Modal set up, as shown in [Deploying Embedding Models on Modal](../ch05/02_bonus_deploying_embedding_models_on_modal.md#1-set-up-modal).

```bash
make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-test MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-stop MODEL=LiquidAI/LFM2.5-350M
```

## Guides

1. [Deploying LLMs on Modal](01_deploying_llms_on_modal.md)

## Code

- [`apps/memory/scripts/modal_model.py`](../../apps/memory/scripts/modal_model.py): the deploy, test, and stop driver
- [`apps/memory/deploy/modal_sglang_llm.py`](../../apps/memory/deploy/modal_sglang_llm.py): the SGLang app for LLMs

## Commands

The guides give the arguments each target needs.

- `make memory-deploy-model`
- `make memory-deploy-model-test`
- `make memory-deploy-model-stop`

## Resources

Links for this chapter will be added here.
