#!/usr/bin/env bash
# Browser end-to-end tests (Playwright) against the whole Compose stack, web container
# included, on a THROWAWAY database. The owner's database is never touched: app containers
# read POSTGRES_DB from .env, so a Compose override points them at the throwaway one, and
# the plain stack is restored afterwards. Usage: make test-e2e [ARGS="--grep keyboard"]
set -euo pipefail
cd "$(dirname "$0")/../.."

E2E_DB="${E2E_DB:-youagent_e2e}"
case "$E2E_DB" in *_e2e) ;; *) echo "E2E_DB must end in _e2e" >&2; exit 2 ;; esac
OUT="tests/e2e/.output"
OVERRIDE="$OUT/compose.e2e.yaml"
mkdir -p "$OUT"

# Only the database user is read from .env; no other secret enters the test processes.
PG_USER="$(sed -n 's/^POSTGRES_USER=//p' .env | tail -n 1)"
PG_USER="${PG_USER:-youagent}"
export PYTHONPATH="$PWD:$PWD/apps/api"
E2E_EMAIL="owner@e2e.youagent.test"
E2E_PASSWORD="$(/opt/homebrew/bin/python3.12 -I -c 'import secrets; print(secrets.token_urlsafe(18))' 2>/dev/null \
  || python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"

psql_admin() {
  docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$PG_USER" -d postgres -qtAc "$1"
}

cleanup() {
  local status=$?
  echo "--- e2e cleanup"
  POSTGRES_DB="$E2E_DB" uv run python tests/e2e/support/e2e_db.py purge || status=1
  # Back to the owner's database for every app container.
  docker compose up -d --wait migrate api worker worker-media beat web >/dev/null || status=1
  psql_admin "DROP DATABASE IF EXISTS \"$E2E_DB\" WITH (FORCE)" || status=1
  rm -f "$OVERRIDE"
  exit "$status"
}

echo "--- e2e: fresh throwaway database $E2E_DB"
docker compose up -d --wait postgres redis garage >/dev/null
psql_admin "DROP DATABASE IF EXISTS \"$E2E_DB\" WITH (FORCE)"
psql_admin "CREATE DATABASE \"$E2E_DB\" OWNER \"$PG_USER\""
trap cleanup EXIT

cat >"$OVERRIDE" <<YAML
services:
  migrate: {environment: {POSTGRES_DB: "$E2E_DB"}}
  api: {environment: {POSTGRES_DB: "$E2E_DB"}}
  worker: {environment: {POSTGRES_DB: "$E2E_DB"}}
  worker-media: {environment: {POSTGRES_DB: "$E2E_DB"}}
  beat: {environment: {POSTGRES_DB: "$E2E_DB"}}
YAML

echo "--- e2e: stack on $E2E_DB (images rebuilt if the code changed)"
docker compose -f compose.yaml -f "$OVERRIDE" up -d --build --wait >/dev/null
printf '%s\n' "$E2E_PASSWORD" | docker compose -f compose.yaml -f "$OVERRIDE" exec -T api \
  youagent create-owner --email "$E2E_EMAIL" --password-stdin

echo "--- e2e: Playwright"
E2E_DB="$E2E_DB" E2E_EMAIL="$E2E_EMAIL" E2E_PASSWORD="$E2E_PASSWORD" \
  E2E_BASE_URL="${E2E_BASE_URL:-http://127.0.0.1:3000}" \
  npx playwright test --config tests/e2e/playwright.config.ts "$@"
