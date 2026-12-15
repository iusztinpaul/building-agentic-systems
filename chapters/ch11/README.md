# Chapter 11: Deploying open-weight models

## Quick start

Serve a small open-weight LLM on Modal, test it, and stop it. It needs Modal set up, as shown in [Deploying embedding models on Modal](../ch05/03_bonus_modal_embeddings.md#1-set-up-modal).

```bash
make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-test MODEL=LiquidAI/LFM2.5-350M
make memory-deploy-model-stop MODEL=LiquidAI/LFM2.5-350M
```

## Give this to your agent

Copy this prompt into a coding agent, such as Claude Code or Codex, opened in your clone of this repository.

```text
Guide me through Chapter 11 of the book "Agent Engineering".
Read docs/agents/guiding-readers.md, then follow it through chapters/ch11/README.md.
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
