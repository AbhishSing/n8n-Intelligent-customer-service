#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <backup_file (.sql.gz | .db)> [kb_backup.tar.gz]"
  exit 1
fi

DB_BACKUP="$1"
KB_BACKUP="${2:-}"

if [[ "$DB_BACKUP" == *.sql.gz ]]; then
  echo "Restoring PostgreSQL from $DB_BACKUP..."
  gunzip -c "$DB_BACKUP" | psql "${DATABASE_URL:?DATABASE_URL must be set}"
elif [[ "$DB_BACKUP" == *.db ]]; then
  echo "Restoring SQLite from $DB_BACKUP..."
  mkdir -p ./data
  cp "$DB_BACKUP" ./data/customer_service.db
fi

if [[ -n "$KB_BACKUP" && -f "$KB_BACKUP" ]]; then
  echo "Restoring KB archive $KB_BACKUP..."
  mkdir -p ./data
  tar -xzf "$KB_BACKUP" -C ./data
fi

echo "Restore complete."
