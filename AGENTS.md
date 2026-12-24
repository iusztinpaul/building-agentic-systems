# Tree: Your rooted personal assistant

Your personal assistant rooted in your memory.

Code used to support the "Agent Engineering" book written by Paul Iusztin and Maxime Labonne published by Manning.

# Key principles you will respect all over your work

- Always prioritize removing instructions over adding more.
- Whenever you add a new harness rule within AGENTS.md or skills, support it with a clear, concise explanation, plus a set of good and bad examples. Example: "File names have at most 4 words, number and prefix included, so they stay easy to scan. Good examples: `chapters/ch03/02_optional_deploying_mongodb.md`, `chapters/ch05/03_bonus_modal_embeddings.md`. Bad examples: `guides/3_2_3_deploying_mongodb.md` (no chapter folder, section number in the name), `04_deploy_memory_pipeline_to_prefect_cloud.md` (8 words)."

# Application 

The application is a monorepo split into two core modules: 
- apps/harness (custom harness; replacement for Claude Code/Pi)
- apps/memory (the assistant's memory)

## Memory

- **Configuration:**
  1. The root `.env` file holds the credentials and the config needed to boot the harness and memory (see `.env.example`). `apps/memory/src/tree/config/settings.py` loads it.
  2. All other memory-app config lives in YAML under `apps/memory/src/tree/config`, loaded by `app_config.py` in that folder.
  3. Operators may override any YAML key with a `TREE_<SECTION>__<KEY>` env var, such as `TREE_EXTRACTION__DEDUP__AUTO_MERGE_THRESHOLD=0.99`. The override is for one-off operations, so never document a knob in `.env.example`.
- **Entry-point scripts** (`apps/memory/scripts/`, `apps/memory/deploy/`) hold only glue code that calls the logic in `apps/memory/src/tree/`. Each one calls `init_logger()` from `tree.logging` at module level.

# Key software design choices when writing Python

- All dates are timezone-aware (UTC by default). We don't accept naive datetime objects.
- Always add types to function/method parameters and return types — even when they return `None`.
- Pipelines must be idempotent, retried, and checkpointed.
- Logging: the native Python logger — never `print`.
- Always Pydantic over dataclasses or typed dicts when defining data structures.
- Python with async patterns.
- Loose clean architecture decoupling infrastructure, serving, app and domain logic:
  - `entities/` defines shared ODMs, enums and other structures used across the project; per-module `types.py` files define types used only within that module or layers upwards.
  - Infrastructure we don't plan to change (MongoDB, Prefect, Opik) is imported directly — not made modular.
  - Flat structure and naming based on actionability rather than dogmatic clean architecture.

# Documentation 

## Finding tech docs

Before writing code against any dependency or external service, use the `tech-docs` skill to ground your answer in real docs.

## General writing docs rules

Written around the book for a top-notch reader experience. Prioritize clarity and use the minimum number of words that convey an idea.

The code is the only source of truth, so the docs never explain what it does. They add what the code cannot hold:
- the scope of the code and book
- how to set up and run the code
- how to get the most out of the book
- key decisions
- landing page stuff

State each idea once and link to it from everywhere else.

## Writing code docs

Write no comments in code, only function and class docstrings. A docstring holds what the code cannot show, such as a reason, a constraint or a unit. Good example: "The ids are sorted so that the shard order is the same on every run." Bad examples: a comment that names the next step, an `Args:` entry that repeats the name and the type, a reference to an issue or to a deleted ADR.

The docstring of an MCP tool or of an ontology `*Properties` class is sent to the model, so edit it as a prompt.

## Repository docs

### User-facing

- `README.md`: repository landing page + pointers.
- `apps/memory/README.md` and `apps/harness/README.md`: one paragraph on what the app does and a pointer to the root README's table of contents. Good example: a 5-line README. Bad example: a configuration table or a command reference in the app README (it belongs in a chapter guide).
- `setup/` and `chapters/chNN/` (one folder per book chapter): all setup and usage docs, so readers run each step as the book reaches it.
  - Every guide reflects a step from the book. Every chapter has a folder, even with no code.
  - Each `chapters/chNN/README.md` holds only the chapter's scope image, quick start, guides, code, commands and resources.
  - The scope image (`assets/chapters/chNN.png`) is the chapter's "This chapter" view of `assets/journey/map.html`, so readers see the chapter's place in the system at a glance. Recapture it whenever `assets/journey/map.html` changes.
  - File names have at most 4 words, number and prefix included, so they stay easy to scan. Good examples: `chapters/ch03/02_optional_deploying_mongodb.md`, `chapters/ch05/03_bonus_modal_embeddings.md`. Bad examples: `guides/3_2_3_deploying_mongodb.md` (no chapter folder, section number in the name), `04_deploy_memory_pipeline_to_prefect_cloud.md` (8 words).
- `assets/journey`: shows the journey through the 12 chapters of the book. This is the source of truth. Whenever we change it, recapture the derivatives:
    - the chapter images: `assets/chapters/chNN.png`
    - the system architecture of the whole design (from ch01): `assets/system_architecture.png` (plus `.svg`)
    - the journey so far GIF (created by taking a screenshot from `map.html` over the 12 chapter): `assets/journey_so_far.gif` 

### Agent-facing

- `.agents/skills/teach-me/`: the skill that guides readers through the setup and the chapters.
- `docs/agents/GLOSSARY.md`: the one name of each concept that is easy to confuse, as the code already explains the rest. Use that name in code, tests, docs, and issues.
  - Update it when two names compete for one concept or one name means two things. Propose the name to the user, as later sessions treat a row as fact, then change the row and every use of the name together. Good example: "Coordinator", because "orchestrator" means Prefect here. Bad example: "Graph file", which has one name and one meaning.
  - Qualify a generic noun with the concept that owns it, so that it cannot clash. Good example: "Memory mode" and "Search mode". Bad example: "mode".
  - A row says what the concept is and which name or concept it is not, in one or two sentences. Good example: the **Worker** row. Bad example: a row that explains how the concept works, which goes stale when the code changes.
- `docs/agents/issue-tracker.md` and `docs/agents/triage-labels.md`: where agent tasks live and what each label means. Write issues with the `to-issues` skill and implement them with the `implement-issues` skill, which runs on the pstack plugin.
- `docs/notes/`: unofficial development notes. Use them only as a last resort to fill in gaps. The ADRs that they cite are deleted, so read one with `git show 3a10c9b:docs/adrs/<file>`.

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
- **Neither app has an integration test suite,** as it was too slow for feedback loops. Each `make <app>-tests` target runs the unit suite, and for e2e checks, run the `verify-memory` skill or, for targeted features, run the `verify-formally` skill

## Verification cadence

If a commit or a PR changes only docs, run only `make pre-commit`, with no tests and no verify skills, as none of them read the docs. Good example: a PR that edits only `chapters/ch03/README.md` runs only pre-commit, even when it leaves draft mode. Bad example: skipping the tests for a commit that edits a guide and `default.yaml`.

After any other commit:

1. Format and lint: `make memory-format-fix && make memory-lint-fix && make memory-format-check && make memory-lint-check`
2. Pre-commit: `make pre-commit`
3. Tests: `make memory-tests`

When a feature is done and its PR is taken out of draft mode, also run and verify the code end-to-end with the `verify-memory` and `verify-formally` skills.

**The first line of every PR description is the total cost of its verification,** so that the reader sees what the PR spent before anything else. Sum the `cost` of every `verify-memory` run made for the PR, failed ones included, and add `verify-formally`, which calls no paid API. Update the line after each new run. Name what the sum leaves out, such as Bright Data on the `full` corpus or a run whose cost was not measured.

- Good: `**Verification cost: $0.0008** (verify-memory: 2 runs, $0.0008; verify-formally: not needed, $0)`.
- Good, for a docs-only PR: `**Verification cost: $0** (docs only, nothing run)`.
- Bad: `Verification cost: low`, or the cost of the last run alone.

# Git

- **Stage only the files you changed, by path,** as several sessions may share this folder. Never run `git add -A`, `git add .`, `git stash`, or `git reset --hard`. Good example: `git add AGENTS.md chapters/ch03/README.md`. Bad example: `git add .`, which also commits another session's half-finished edits.
