#!/bin/bash
# SessionStart hook for all runtime setup. Never fails the session. On any problem it logs to
# $TMPDIR/tree-session-start.log and exits 0.
#
# On every exit it writes "<boot_id> <status>" to $TMPDIR/tree-session-ready, which releases the
# MCP servers held by scripts/mcp_wait_for_session_start.sh. The boot_id keeps a marker from before
# a container restart from releasing them early. Add new setup above the final status line.
set -uo pipefail

echo '{"async": true, "asyncTimeout": 600000}'

cd "${CLAUDE_PROJECT_DIR:-.}"
log="${TMPDIR:-/tmp}/tree-session-start.log"
ready="${TMPDIR:-/tmp}/tree-session-ready"
exec >>"$log" 2>&1
echo "--- $(date -u +%FT%TZ) session-start"

status="failed:unknown"
trap 'echo "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null) $status" >"$ready"; echo "status: $status"' EXIT

# Prod uses Atlas and Prefect Cloud.
if [ "$(cat .env.target 2>/dev/null)" = "prod" ]; then
  status="skipped:prod"; echo "env target is prod; skipping local infra"; exit 0
fi
if [ ! -f .env ]; then
  status="failed:no-env"; echo ".env missing; run scripts/setup.sh first"; exit 0
fi

# Cloud sessions have the Docker CLI but no running daemon. Locally, the user starts Docker.
if ! docker info >/dev/null 2>&1; then
  if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
    # A restarted container keeps the old pidfiles, and dockerd exits at once when their PID is reused.
    pgrep -x dockerd >/dev/null || rm -f /var/run/docker.pid /var/run/docker/containerd/containerd.pid
    nohup dockerd >"${TMPDIR:-/tmp}/dockerd.log" 2>&1 &
    # After a container restart dockerd can take over 30 s to answer.
    for _ in $(seq 1 120); do docker info >/dev/null 2>&1 && break; sleep 1; done
  fi
  if ! docker info >/dev/null 2>&1; then
    status="failed:docker"; echo "Docker daemon not reachable; skipping local infra"; exit 0
  fi
fi

# The retry covers Docker Hub rate limits (429) on the first image pull.
make local-start-infra || { sleep 15; make local-start-infra; } \
  || { status="failed:infra"; echo "make local-start-infra failed"; exit 0; }

# The MCP server builds search indexes through mongot, which starts last.
for _ in $(seq 1 60); do
  (exec 3<>"/dev/tcp/localhost/${MONGOT_PORT:-27028}") 2>/dev/null && break
  sleep 1
done

# A fresh cloud container has an empty database, and every memory tool fails until the user exists.
# Cloud only, as locally the current user is the developer's choice.
if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ] && [ -n "${TREE_USER_IDENTIFIER:-}" ]; then
  make memory-signup USER_IDENTIFIER="$TREE_USER_IDENTIFIER" \
    || { sleep 10; make memory-signup USER_IDENTIFIER="$TREE_USER_IDENTIFIER"; } \
    || { status="failed:signup"; echo "make memory-signup failed"; exit 0; }
fi

status="ready"
exit 0
