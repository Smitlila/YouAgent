#!/usr/bin/env bash
# Restore a custom-format dump made by backup.sh.
#
#   infra/scripts/restore.sh backups/file.dump    # into youagent_restore_check (safe check)
#   TARGET_DB=name infra/scripts/restore.sh file.dump
#
# Overwriting the main database is destructive and needs FORCE=1. Stop api,
# worker and beat first (`docker compose stop api worker beat`).
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: restore.sh <dump-file>" >&2
  exit 2
fi
# Make a relative dump path absolute before changing directory.
dump_arg="$1"
[[ "$dump_arg" == /* ]] || dump_arg="$PWD/$dump_arg"
cd "$(dirname "$0")/../.."

# Safety checks come first, before the dump file is even looked at.
target_db="${TARGET_DB:-youagent_restore_check}"
if [[ ! "$target_db" =~ ^[A-Za-z0-9_]{1,63}$ ]]; then
  echo "restore: invalid database name" >&2
  exit 2
fi
main_db="$(docker compose exec -T postgres sh -c 'printf %s "$POSTGRES_DB"')"
if [[ "$target_db" == "$main_db" && "${FORCE:-0}" != "1" ]]; then
  echo "restore: refusing to overwrite the main database '$main_db'." >&2
  echo "restore: stop api, worker and beat, then re-run with FORCE=1." >&2
  exit 2
fi
if [[ ! -s "$dump_arg" ]]; then
  echo "restore: dump file not found or empty: $1" >&2
  exit 2
fi

docker compose exec -T postgres pg_restore --list >/dev/null <"$dump_arg"
docker compose exec -T postgres sh -c \
  'dropdb -U "$POSTGRES_USER" --if-exists --force "$1" && createdb -U "$POSTGRES_USER" "$1"' \
  sh "$target_db"
docker compose exec -T postgres sh -c \
  'pg_restore -U "$POSTGRES_USER" --no-owner --exit-on-error --single-transaction --dbname="$1"' \
  sh "$target_db" <"$dump_arg"
revision="$(docker compose exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" --dbname="$1" -tAc "SELECT version_num FROM alembic_version"' \
  sh "$target_db")"
echo "Restored $1 into $target_db (migration revision: ${revision:-none})."
