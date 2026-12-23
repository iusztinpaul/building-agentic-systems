#!/bin/bash
# Hold an MCP server until .claude/hooks/session-start.sh has finished for this boot. Cloud only,
# as locally the developer runs the infra. Never write to stdout, as it is the MCP stdio channel.
set -uo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  ready="${TMPDIR:-/tmp}/tree-session-ready"
  boot="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
  # 210 s stays under MCP_TIMEOUT (240 s in .claude/settings.json), so the server still starts
  # and reports its own error when the hook never runs.
  for _ in $(seq 1 210); do
    grep -q "^$boot " "$ready" 2>/dev/null && break
    sleep 1
  done
fi

exec "$@"
