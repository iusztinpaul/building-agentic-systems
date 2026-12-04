#!/bin/bash
# Bootstrap a fresh machine (cloud environment, CI runner, laptop) for this repo:
# tools, the local .env, and the dependencies of both apps. Idempotent - safe to
# re-run. Runs from any directory; needs uv, bun and npm already installed.
set -euo pipefail
export PATH="$HOME/.local/bin:$HOME/.bun/bin:$PATH"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# mongosh: the MongoDB shell AGENTS.md expects on the system.
command -v mongosh >/dev/null || npm install -g mongosh

# The Makefiles refuse to run without .env. Locally, the placeholders are enough
# for unit tests. In cloud sessions the environment's variables are the source:
# .env.injected holds only stand-ins for proxy-injected API keys, because a
# copied placeholder would win over the environment under `make`
# (e.g. BRIGHTDATA_UNLOCKER_ZONE=your-brightdata-unlocker-zone).
if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  [ -f .env ] || cp .env.injected .env
else
  [ -f .env ] || cp .env.example .env
fi

# Python 3.14 + memory deps (incl. sentence-transformers / modal, as in CI).
(cd apps/memory && uv sync --extra local-models)

# Harness deps.
(cd apps/harness && bun install --frozen-lockfile)

# Pre-build the pre-commit hook environments.
uv run --project apps/memory pre-commit install-hooks
