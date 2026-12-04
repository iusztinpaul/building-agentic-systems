#!/bin/bash
# Hold an MCP server until .claude/hooks/session-start.sh has finished this
# boot's runtime setup, then start it. Cloud only: locally the infra is the
# developer's, so the server starts at once. Never write to stdout: it is the
# MCP stdio channel.
# Usage (from .mcp.json): bash scripts/mcp_wait_for_session_start.sh <cmd> [args...]
set -uo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  ready="${TMPDIR:-/tmp}/tree-session-ready"
  boot="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
  # 210 s: under MCP_TIMEOUT (240 s in .claude/settings.json), so a hook that
  # never runs still lets the server start and report its own error.
  for _ in $(seq 1 210); do
    grep -q "^$boot " "$ready" 2>/dev/null && break
    sleep 1
  done
fi

exec "$@"
