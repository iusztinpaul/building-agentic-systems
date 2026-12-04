#!/bin/bash
# Bootstrap a fresh machine (cloud environment, CI runner, laptop) for this repo:
# tools, the local .env, and the dependencies of both apps. Idempotent - safe to
# re-run. Runs from any directory; needs uv, bun and npm already installed.
set -euo pipefail
export PATH="$HOME/.local/bin:$HOME/.bun/bin:$PATH"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# mongosh: the MongoDB shell AGENTS.md expects on the system.
command -v mongosh >/dev/null || npm install -g mongosh

# The Makefiles refuse to run without .env; the placeholders are enough for unit tests.
[ -f .env ] || cp .env.example .env

# Python 3.14 + memory deps (incl. sentence-transformers / modal, as in CI).
(cd apps/memory && uv sync --extra local-models)

# Harness deps.
(cd apps/harness && bun install --frozen-lockfile)

# Pre-build the pre-commit hook environments.
uv run --project apps/memory pre-commit install-hooks
