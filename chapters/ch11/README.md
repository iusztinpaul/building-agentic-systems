# Chapter 11: Deploying open-weight models

![The part of the system Chapter 11 covers, highlighted on the architecture diagram](../../assets/chapters/ch11.png)

*Highlighted: what this chapter covers. Faded: the rest of the system.*

## Quick start

Serve a small open-weight LLM on Modal, test it, and stop it. It needs Modal set up, as shown in [Deploying embedding models on Modal](../ch05/03_bonus_modal_embeddings.md#1-set-up-modal).

```bash
make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-test MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-stop MODEL=LiquidAI/LFM2.5-350M
```

## Guides

1. [Deploying LLMs on Modal](01_deploying_modal_llms.md)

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
