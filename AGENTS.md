# Tree — your rooted personal assistant

A personal assistant rooted in a knowledge-graph memory, powered by ontologies, LLMs, and agents.

Code used to support the "Agent Engineering" book written by Paul Iusztin and Maxime Labonne published by Manning.

# Key principles you will respect all over your work

- Always prioritize removing instructions over adding more.
- Whenever you add a new rule within the memory (such as AGENTS.md), resources or skills, support it with a clear, concise explanation, plus a set of good and bad examples. Good examples: "a 200-token chunk size", "sub-100ms latency". Bad examples: "a powerful architecture", "a robust pipeline".

# Memory

- **Configuration:** done in two layers, plus an escape hatch:
  1. The root `.env` file injects environment variables (credentials + higher-level config needed to boot the harness and memory; see `.env.example`). Loaded at runtime via `apps/memory/src/tree/config/settings.py`.
  2. All memory-app config lives in YAML under `apps/memory/src/tree/config`, loaded at `apps/memory/src/tree/config/app_config.py`.
  3. **Escape hatch.** Operators may override any YAML key via `TREE_<SECTION>__<KEY>` env vars — e.g. `TREE_EXTRACTION__DEDUP__AUTO_MERGE_THRESHOLD=0.99`. Mechanism: `_apply_env_overrides` in `app_config.py`. For emergency one-shot ops use; new knobs should not be documented in `.env.example`.
- **Entry-point scripts** (`apps/memory/scripts/`, `apps/memory/deploy/`): no business logic — load it from `apps/memory/src/tree/` and write only the glue code to call it. Must call `init_logger()` from `tree.logging` at module level to configure logging.

# Key software design choices

- All dates are timezone aware (UTC by default). We don't accept naive datetime objects.
- Always add types to function/method parameters and return types — even when they return `None`.
- Pipelines must be idempotent, retried, and checkpointed.
- Logging: the native Python logger — never `print`.
- Always Pydantic over dataclasses or typed dicts when defining data structures.
- Python with async patterns.
- Loose clean architecture decoupling infrastructure, serving, app and domain logic:
  - `entities/` defines shared ODMs, enums and other structures used across the project; per-module `types.py` files define types used only within that module or layers upwards.
  - Infrastructure we don't plan to change (MongoDB, Prefect, Opik) is imported directly — not made modular.
  - Flat structure and naming based on actionability rather than dogmatic clean architecture.

# Finding documentation

Before writing code against any dependency or external service, use the `tech-docs` skill.

# Writing documentation

Never explain the code in the documentation. The documentation should add only extra knowledge on top, such as:
- the scope of the code and book
- how to set up and run the code
- how to get the most out of the book
- key decisions
- landing page stuff

And not to explain what the code does. We have the code for that, as the ONLY source of truth. So keep the docs short and sweet.

Never repeat ideas. Instead, use references to existing docs.

## In code

Don't write any comments in code. Only function/classes docs.

## Documentation

User-facing:
- README.md: repository landing page + pointers
- apps/memory/README.md and apps/harness/README.md: one paragraph on what the app does and a pointer to the root README's table of contents. Nothing else. Good example: a 5-line README. Bad example: a configuration table or a command reference in the app README (it belongs in a chapter guide).
- setup/ and chapters/chNN/ (one folder per book chapter): book-scoped documentation; every guide reflects a step from the book, and every chapter has a folder, even with no code, and each chapters/chNN/README.md only holds the chapter's scope image, quick start, guides, code, commands and resources. The scope image (`assets/chapters/chNN.png`) is the chapter's "This chapter" view of `assets/journey/map.html`, so readers see the chapter's place in the system at a glance; recapture it whenever the chapter's `parts` in `assets/journey/chapters.js` change. Good example: adding `memory_store` to Chapter 11's parts and recapturing `ch11.png`. Bad example: an image that still shows the old highlights. Agent prompts don't go in any README, as the `teach-me` skill guides readers. The root README alone tells readers how to start it. All setup and usage docs live there, so readers run each step as the book reaches it. Guides that go beyond the book's main path carry a `bonus_` prefix, and the cloud deployment ones an `optional_` prefix, as everything also runs locally. File names have at most 4 words, number and prefix included, so they stay easy to scan. Good examples: `chapters/ch03/02_optional_deploying_mongodb.md`, `chapters/ch05/03_bonus_modal_embeddings.md`. Bad example: `guides/3_2_3_deploying_mongodb.md` (no chapter folder, section number in the name), `04_deploy_memory_pipeline_to_prefect_cloud.md` (8 words).

Agent-facing:
- GLOSSARY.md: domain used by agents during development
- .agents/skills/teach-me/: the skill that guides readers through the setup and the chapters. When a chapter's scope changes, update its entry in `assets/journey/chapters.js`, which also drives the map in `assets/journey/map.html`
- docs/agents/: core agent documentation 
- docs/notes/: random notes used during development. Nothing official. Don't take it for granted. Use it only as the last resort to fill in gaps. 

# Running commands

We manage all core commands through GNU Make (see [`Makefile`](Makefile)); run everything with `make ...`. `uv` manages the `apps/memory` Python project (`uv run <command>`); `bun` manages the `apps/harness` TypeScript project (`bun run <command>`).

- `make help` — list all root targets.

## Environments

We have two environments: `local` (Docker-based, loads `.env`) and `production` (Cloud, loads `.env.prod`)

Run `make env-status` to see which environment is currently active. Switch between environments by running `make env-local` / `make env-prod`.

## Infrastructure & external-service CLIs

Use the CLIs installed directly on the system: `mongosh` (any MongoDB instance), `gh` (the remote GitHub repo — PRs, issues, Actions).

Run `uv`-managed CLIs from the repo root with `uv --directory apps/memory run ...` (or `uv run ...` from `apps/memory/`): `python ...`, `prefect ...` (deployments served in `apps/memory/src/tree/orchestrator.py` run with `prefect deployment run [DEPLOYMENT_NAME]`), `modal ...`, `opik ...`. Deps available in `apps/memory/pyproject.toml`.

# Testing & QA

**Always run tests via the `make memory-*` targets, not a bare `uv run pytest`.** The Makefile does `include .env`/`export`, so credentials like `VOYAGE_API_KEY` are present; a bare `uv run pytest` does NOT load `.env`, so live-model tests fail with "Voyage API key is required" — which looks like real breakage but is just a missing-env artifact of the wrong invocation.

**Run tests only with the LOCAL env target (`make env-status` → local).** With `.env.target=prod` the suite hits the Atlas cluster, where index-creating tests fail with "The maximum number of FTS indexes has been reached for this instance size" (M0 cap) — and tests must not write to prod anyway. direnv exports the prod vars into every shell, so switch with `make env-local` rather than `--env-file` overrides, which do NOT win over already-exported vars.

## Verification cadence

If a commit changes only docs, run only `make pre-commit`, as no code check or test reads them. Good example: a commit that edits `chapters/ch03/README.md` runs only pre-commit. Bad example: skipping the tests for a commit that edits a guide and `default.yaml`.

After every other commit to git:

1. Format and lint: `make memory-format-fix && make memory-lint-fix && make memory-format-check && make memory-lint-check`
2. Pre-commit: `make pre-commit`
3. Tests: `make memory-tests`

When a feature is done and ready for PR, ALWAYS run:

4. For a bigger memory change, run the `verify-memory` skill on the modules the diff touches, and add the `e2e` label to the PR: the E2E workflow runs the same `make memory-verify` and must end `RESULT: PASS`. Bigger: extraction, chunking, indexing, retrieval, MCP, pipeline or orchestration logic, a dependency or model upgrade. Not bigger: docs, tests only, a config value, a rename. Bad: dropping the label because the unit tests pass, or merging on a FAIL you called flaky.

NEITHER app has an integration test suite (deleted deliberately — too slow for feedback loops); each `make <app>-tests` target runs the unit suite.

# Git

- **Commit and push only when the user asks,** so they can review the change first. Good example: finish the edit, then ask whether to commit. Bad example: committing because the tests passed.
- **Stage only the files you changed, by path,** as several sessions may share this folder. Never run `git add -A`, `git add .`, `git stash`, or `git reset --hard`. Good example: `git add AGENTS.md chapters/ch03/README.md`. Bad example: `git add .`, which also commits another session's half-finished edits.

# Agent skills

- **Issue tracker:** GitHub Issues, via the `gh` CLI. See `docs/agents/issue-tracker.md`.
- **Triage labels:** `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.
- **Domain docs:** one `GLOSSARY.md` at the repo root. See `docs/agents/domain.md`.
