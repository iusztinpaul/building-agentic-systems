# Tree — your rooted personal assistant

A personal assistant rooted in a knowledge-graph memory, powered by ontologies, LLMs, and agents.

Code used to support the "Agent Engineering" book written by Paul Iusztin and Maxime Labonne published by Manning.

# Key principles you will respect all over your work

- Always prioritize removing instructions over adding more.
- Whenever you add a new rule within the memory (such as AGENTS.md), resources or skills, support it with a clear, concise explanation, plus a set of good and bad examples. Good examples: "a 200-token chunk size", "sub-100ms latency". Bad examples: "a powerful architecture", "a robust pipeline".

# Memory

- **Configuration:**
  1. The root `.env` file holds the credentials and the config needed to boot the harness and memory (see `.env.example`). `apps/memory/src/tree/config/settings.py` loads it.
  2. All other memory-app config lives in YAML under `apps/memory/src/tree/config`, loaded by `app_config.py` in that folder.
  3. Operators may override any YAML key with a `TREE_<SECTION>__<KEY>` env var, such as `TREE_EXTRACTION__DEDUP__AUTO_MERGE_THRESHOLD=0.99`. The override is for one-off operations, so never document a knob in `.env.example`.
- **Entry-point scripts** (`apps/memory/scripts/`, `apps/memory/deploy/`) hold only glue code that calls the logic in `apps/memory/src/tree/`. Each one calls `init_logger()` from `tree.logging` at module level.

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

The code is the only source of truth, so the docs never explain what it does. They add what the code cannot hold:
- the scope of the code and book
- how to set up and run the code
- how to get the most out of the book
- key decisions
- landing page stuff

State each idea once and link to it from everywhere else.

## In code

Write no comments, only function and class docstrings. A docstring holds what the code cannot show, such as a reason, a constraint or a unit. Good example: "The ids are sorted so that the shard order is the same on every run." Bad examples: a comment that names the next step, an `Args:` entry that repeats the name and the type, a reference to an issue or to a deleted ADR.

The docstring of an MCP tool or of an ontology `*Properties` class is sent to the model, so edit it as a prompt.

## User-facing

- `README.md`: repository landing page + pointers.
- `apps/memory/README.md` and `apps/harness/README.md`: one paragraph on what the app does and a pointer to the root README's table of contents. Good example: a 5-line README. Bad example: a configuration table or a command reference in the app README (it belongs in a chapter guide).
- `setup/` and `chapters/chNN/` (one folder per book chapter): all setup and usage docs, so readers run each step as the book reaches it.
  - Every guide reflects a step from the book. Every chapter has a folder, even with no code.
  - Each `chapters/chNN/README.md` holds only the chapter's scope image, quick start, guides, code, commands and resources.
  - The scope image (`assets/chapters/chNN.png`) is the chapter's "This chapter" view of `assets/journey/map.html`, so readers see the chapter's place in the system at a glance. Recapture it whenever the chapter's `parts` in `assets/journey/chapters.js` change. Good example: adding `memory_store` to Chapter 11's parts and recapturing `ch11.png`. Bad example: an image that still shows the old highlights.
  - Agent prompts don't go in any README, as the `teach-me` skill guides readers. The root README alone tells readers how to start it.
  - Guides that go beyond the book's main path carry a `bonus_` prefix, and the cloud deployment ones an `optional_` prefix, as everything also runs locally.
  - File names have at most 4 words, number and prefix included, so they stay easy to scan. Good examples: `chapters/ch03/02_optional_deploying_mongodb.md`, `chapters/ch05/03_bonus_modal_embeddings.md`. Bad examples: `guides/3_2_3_deploying_mongodb.md` (no chapter folder, section number in the name), `04_deploy_memory_pipeline_to_prefect_cloud.md` (8 words).

## Agent-facing

- `.agents/skills/teach-me/`: the skill that guides readers through the setup and the chapters. When a chapter's scope changes, update its entry in `assets/journey/chapters.js`, which also drives the map in `assets/journey/map.html`.
- `docs/agents/`: core agent documentation.
- `docs/notes/`: unofficial development notes. Use them only as a last resort to fill in gaps.

# Running commands

Run all core commands through GNU Make (see [`Makefile`](Makefile)). `make help` lists the root targets. `uv` manages the `apps/memory` Python project and `bun` manages the `apps/harness` TypeScript project.

## Environments

We have two environments: `local` (Docker-based, loads `.env`) and `production` (Cloud, loads `.env.prod`). `make env-status` shows the active one. `make env-local` and `make env-prod` switch between them.

## Infrastructure & external-service CLIs

Use the CLIs installed directly on the system: `mongosh` (any MongoDB instance), `gh` (the remote GitHub repo — PRs, issues, Actions).

Run the `uv`-managed CLIs (`python`, `prefect`, `modal`, `opik`) from the repo root with `uv --directory apps/memory run ...`. Run a deployment served in `apps/memory/src/tree/orchestrator.py` with `prefect deployment run [DEPLOYMENT_NAME]`.

# Testing & QA

- **Run tests via the `make memory-*` targets, never a bare `uv run pytest`.** The Makefile exports `.env` and a bare run does not, so live-model tests fail with "Voyage API key is required".
- **Run tests only in the local environment.** With `.env.target=prod` the suite writes to the Atlas cluster, where index-creating tests fail with "The maximum number of FTS indexes has been reached for this instance size". direnv exports the prod vars into every shell and an `--env-file` override does not win over them, so switch with `make env-local`.
- **Neither app has an integration test suite,** as it was too slow for feedback loops. Each `make <app>-tests` target runs the unit suite, and running the real pipelines is the e2e check.

## Verification cadence

If a commit changes only docs, run only `make pre-commit`, as no code check or test reads them. Good example: a commit that edits `chapters/ch03/README.md` runs only pre-commit. Bad example: skipping the tests for a commit that edits a guide and `default.yaml`.

After any other commit:

1. Format and lint: `make memory-format-fix && make memory-lint-fix && make memory-format-check && make memory-lint-check`
2. Pre-commit: `make pre-commit`
3. Tests: `make memory-tests`

When a feature is done and ready for PR, and it is a bigger memory change, also run the `verify-memory` skill on the modules the diff touches, and add the `e2e` label to the PR: the E2E workflow runs the same `make memory-verify` and must end `RESULT: PASS`. Bigger: extraction, chunking, indexing, retrieval, MCP, pipeline or orchestration logic, a dependency or model upgrade. Not bigger: docs, tests only, a config value, a rename. Bad: dropping the label because the unit tests pass, or merging on a FAIL you called flaky.

# Git

- **Commit and push only when the user asks,** so they can review the change first. Good example: finish the edit, then ask whether to commit. Bad example: committing because the tests passed.
- **Stage only the files you changed, by path,** as several sessions may share this folder. Never run `git add -A`, `git add .`, `git stash`, or `git reset --hard`. Good example: `git add AGENTS.md chapters/ch03/README.md`. Bad example: `git add .`, which also commits another session's half-finished edits.

# Agent skills

- **Issue tracker:** GitHub Issues, via the `gh` CLI. See `docs/agents/issue-tracker.md`.
- **Triage labels:** `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.
- **Domain docs:** one `GLOSSARY.md` at the repo root. See `docs/agents/domain.md`.
