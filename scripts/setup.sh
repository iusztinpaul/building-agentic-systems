#!/bin/bash
# Bootstrap a fresh machine for this repo. Safe to re-run. Needs uv, bun and npm.
set -euo pipefail
export PATH="$HOME/.local/bin:$HOME/.bun/bin:$PATH"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

command -v mongosh >/dev/null || npm install -g mongosh

# In cloud sessions the environment's variables are the source. A placeholder copied from
# .env.example would win over them under `make`, so .env.injected holds only stand-ins for the
# API keys that the proxy injects.
if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  [ -f .env ] || cp .env.injected .env
else
  [ -f .env ] || cp .env.example .env
fi

(cd apps/memory && uv sync --extra modal)
(cd apps/harness && bun install --frozen-lockfile)

uv run --project apps/memory pre-commit install-hooks
