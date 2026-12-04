#!/bin/bash
# SessionStart hook: the ONE place for runtime setup. Brings up the local Docker
# infra (MongoDB + mongot + Prefect, via `make local-start-infra`) and, in cloud
# sessions, signs up TREE_USER_IDENTIFIER, so tests, pipelines and the memory MCP
# tools work from the first prompt. Skips the prefect-worker image: sessions
# serve workflows from their own checkout (make memory-serve-workflows). Runs
# async, so the session never waits on image pulls. Never fails the session: on
# any problem it logs and exits 0. Log: $TMPDIR/tree-session-start.log.
#
# On EVERY exit it writes "<boot_id> <status>" to $TMPDIR/tree-session-ready.
# scripts/mcp_wait_for_session_start.sh holds MCP servers until that line exists
# for the current boot; boot_id keeps a marker from before a container restart
# from releasing them early. Add new runtime setup ABOVE the final status line.
set -uo pipefail

echo '{"async": true, "asyncTimeout": 600000}'

cd "${CLAUDE_PROJECT_DIR:-.}"
log="${TMPDIR:-/tmp}/tree-session-start.log"
ready="${TMPDIR:-/tmp}/tree-session-ready"
exec >>"$log" 2>&1
echo "--- $(date -u +%FT%TZ) session-start"

status="failed:unknown"
trap 'echo "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null) $status" >"$ready"; echo "status: $status"' EXIT

# Prod targets Atlas + Prefect Cloud: no local infra to start.
if [ "$(cat .env.target 2>/dev/null)" = "prod" ]; then
  status="skipped:prod"; echo "env target is prod; skipping local infra"; exit 0
fi
# The Makefile refuses to run without .env (scripts/setup.sh creates it).
if [ ! -f .env ]; then
  status="failed:no-env"; echo ".env missing; run scripts/setup.sh first"; exit 0
fi

# Cloud sessions have the Docker CLI but no running daemon: start one.
# Locally, Docker Desktop / the system daemon is the user's to start.
if ! docker info >/dev/null 2>&1; then
  if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
    # A restarted container keeps the previous boot's pidfiles; when their PID
    # is reused, dockerd exits at once ("process with PID 174 is still running").
    pgrep -x dockerd >/dev/null || rm -f /var/run/docker.pid /var/run/docker/containerd/containerd.pid
    nohup dockerd >"${TMPDIR:-/tmp}/dockerd.log" 2>&1 &
    # 120 s: after a container restart dockerd can take over 30 s to answer.
    for _ in $(seq 1 120); do docker info >/dev/null 2>&1 && break; sleep 1; done
  fi
  if ! docker info >/dev/null 2>&1; then
    status="failed:docker"; echo "Docker daemon not reachable; skipping local infra"; exit 0
  fi
fi

# On a Linux host bind-mounted secrets keep their host owner and mode, and both
# images refuse a secret file that is "too open" (git checks them out 644):
# mongod (uid 1000) its keyfile, mongot (root) its passwordFile. Docker Desktop
# on macOS masks this.
if [ "$(uname -s)" = "Linux" ] && [ "$(id -u)" = "0" ]; then
  chown 1000:1000 docker/mongodb/keyfile && chmod 400 docker/mongodb/keyfile
  chmod 400 docker/mongot/passwordFile
fi

# Idempotent: a no-op when the containers are already up. One retry covers
# transient Docker Hub rate limits (429) on the first image pull.
make local-start-infra || { sleep 15; make local-start-infra; } \
  || { status="failed:infra"; echo "make local-start-infra failed"; exit 0; }

# The MCP server builds search indexes through mongot at boot; mongot starts last.
for _ in $(seq 1 60); do
  (exec 3<>"/dev/tcp/localhost/${MONGOT_PORT:-27028}") 2>/dev/null && break
  sleep 1
done

# A fresh cloud container starts with an empty database, so every memory tool
# answers "No user with identifier ..." until the user exists. Signup is
# idempotent (an existing user is only set current). Cloud only: locally the
# current user is the developer's choice.
if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ] && [ -n "${TREE_USER_IDENTIFIER:-}" ]; then
  make memory-signup USER_IDENTIFIER="$TREE_USER_IDENTIFIER" \
    || { sleep 10; make memory-signup USER_IDENTIFIER="$TREE_USER_IDENTIFIER"; } \
    || { status="failed:signup"; echo "make memory-signup failed"; exit 0; }
fi

status="ready"
exit 0
