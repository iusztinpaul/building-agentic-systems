#!/bin/bash
# Check that the base setup from setup/README.md works. Run it with `make check-setup`.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

failed=0
ok() { printf '[OK]   %s\n' "$1"; }
fail() { printf '[FAIL] %s\n       Fix: %s\n' "$1" "$2"; failed=1; }
finish() {
  if [ "$failed" = 0 ]; then
    printf '\nYour setup works. Continue with chapters/ch01/README.md.\n'
  else
    printf '\nFix the first [FAIL] above, then run `make check-setup` again.\nMore help: setup/04_troubleshooting.md\n'
  fi
  exit "$failed"
}

if command -v uv >/dev/null; then ok "uv is installed"; else
  fail "uv is not installed" "see setup/01_installing_the_tools.md, then open a new terminal"
fi

if ! command -v docker >/dev/null; then
  fail "Docker is not installed" "see setup/01_installing_the_tools.md"
elif ! docker compose version >/dev/null 2>&1; then
  fail "Docker Compose is not installed" "see setup/01_installing_the_tools.md"
elif ! docker info >/dev/null 2>&1; then
  fail "Docker is not running" "start Docker Desktop and wait until it says it is running"
else
  ok "Docker is running"
fi

if [ "$(cat .env.target 2>/dev/null)" = "prod" ]; then
  fail "The production environment is active" "make env-local"
elif [ -f .env ]; then ok ".env exists"; else
  fail ".env is missing" "cp .env.example .env"
fi

[ "$failed" = 0 ] || finish

running="$(docker compose --env-file .env ps --services --status running 2>/dev/null)"
for service in mongodb mongot prefect-server prefect-worker; do
  if grep -qx "$service" <<<"$running"; then ok "$service is running"; else
    fail "$service is not running" "make local-start"
  fi
done
[ "$failed" = 0 ] || finish

if make --no-print-directory memory-check-db >/dev/null 2>&1; then ok "The database answers"; else
  fail "The database does not answer" "run make memory-check-db to see the error"
fi

api="http://127.0.0.1:${PREFECT_PORT:-4200}/api"
deployments=0
for _ in $(seq 1 30); do
  deployments="$(curl -s -X POST -H 'Content-Type: application/json' -d '{}' "$api/deployments/count")"
  [ "${deployments:-0}" -ge 4 ] 2>/dev/null && break
  sleep 2
done
if [ "${deployments:-0}" -ge 4 ] 2>/dev/null; then ok "Prefect lists the pipelines"; else
  fail "Prefect does not list the pipelines" "run docker compose logs prefect-worker to see the error"
fi

if make --no-print-directory memory-whoami >/dev/null 2>&1; then ok "Your user exists"; else
  fail "You have no user yet" "with your own email, run make memory-signup USER_IDENTIFIER=your-email@example.com"
fi

finish
