#!/usr/bin/env bash
# Back up a YouAgent PostgreSQL database from the running Compose stack.
#
#   infra/scripts/backup.sh                       # main database -> backups/
#   SOURCE_DB=name BACKUP_DIR=dir infra/scripts/backup.sh
#
# Writes a custom-format dump (mode 600), verifies it is readable, and prints its path.
set -euo pipefail

# A relative BACKUP_DIR means relative to the caller's directory; the default is <repo>/backups.
backup_dir="${BACKUP_DIR:-}"
if [[ -n "$backup_dir" && "$backup_dir" != /* ]]; then
  backup_dir="$PWD/$backup_dir"
fi
cd "$(dirname "$0")/../.."
backup_dir="${backup_dir:-$PWD/backups}"
main_db="$(docker compose exec -T postgres sh -c 'printf %s "$POSTGRES_DB"')"
source_db="${SOURCE_DB:-$main_db}"
if [[ ! "$source_db" =~ ^[A-Za-z0-9_]{1,63}$ ]]; then
  echo "backup: invalid database name" >&2
  exit 2
fi

umask 077
mkdir -p "$backup_dir"
target="$backup_dir/youagent-${source_db}-$(date -u +%Y%m%dT%H%M%SZ).dump"
partial="$target.partial"
trap 'rm -f "$partial"' EXIT

docker compose exec -T postgres sh -c \
  'pg_dump -U "$POSTGRES_USER" --format=custom --no-owner --dbname="$1"' sh "$source_db" \
  >"$partial"
if [[ ! -s "$partial" ]]; then
  echo "backup: dump is empty" >&2
  exit 1
fi
# Fail now, not at restore time, if the archive is unreadable.
docker compose exec -T postgres pg_restore --list >/dev/null <"$partial"

mv "$partial" "$target"
trap - EXIT
echo "$target"
