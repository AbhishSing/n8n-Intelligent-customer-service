#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${1:-./backups}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"

if [[ -n "${DATABASE_URL:-}" && "${DATABASE_URL}" == postgresql* ]]; then
  echo "Backing up PostgreSQL..."
  pg_dump "$DATABASE_URL" | gzip > "$BACKUP_DIR/pg_backup_${TIMESTAMP}.sql.gz"
elif [[ -f "./data/customer_service.db" ]]; then
  echo "Backing up SQLite database..."
  sqlite3 "./data/customer_service.db" ".backup '${BACKUP_DIR}/sqlite_backup_${TIMESTAMP}.db'"
fi

if [[ -d "./data/kb" ]]; then
  echo "Archiving KB & vector index..."
  tar -czf "$BACKUP_DIR/kb_backup_${TIMESTAMP}.tar.gz" -C "./data" kb
fi

echo "Backup completed in ${BACKUP_DIR} (timestamp=${TIMESTAMP})"
