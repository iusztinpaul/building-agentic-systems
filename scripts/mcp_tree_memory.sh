#!/bin/bash
# Start the tree-memory MCP server that .env.target selects. Reads .env.target itself, as the
# desktop app loads no shell environment. Never write to stdout, as it is the MCP stdio channel.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [ "$(cat .env.target 2>/dev/null)" = "prod" ]; then
  exec uv --directory apps/memory run --env-file ../../.env.prod python scripts/serve_mcp.py --cloud
fi

exec bash scripts/mcp_wait_for_session_start.sh \
  uv --directory apps/memory run --env-file ../../.env python scripts/serve_mcp.py
