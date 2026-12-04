#!/bin/bash
# Start an MCP server once MongoDB accepts connections (cloud sessions only).
# Usage (from .mcp.json): bash scripts/mcp_wait_for_mongo.sh <command> [args...]
#
# Cloud sessions start MCP servers alongside the async SessionStart hook, which
# needs ~50 s to bring MongoDB up. The server's boot needs Mongo, so without
# this wait it misses Claude Code's MCP startup timeout (MCP_TIMEOUT, 30 s by
# default; the cloud environment raises it). Locally Mongo is already up (or is
# Atlas), so the command starts at once. Never write to stdout: it is the MCP
# stdio channel.
set -uo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  # mongod AND mongot: the server's boot builds search indexes through mongot,
  # which the hook starts last.
  host="${MONGO_HOST:-localhost}"
  for port in "${MONGO_PORT:-27017}" "${MONGOT_PORT:-27028}"; do
    for _ in $(seq 1 180); do
      (exec 3<>"/dev/tcp/$host/$port") 2>/dev/null && break
      sleep 1
    done
  done
fi

exec "$@"
