#!/usr/bin/env bash
# SBID daily database backup.
# Uses SQLite's online backup inside the running container, so the copy is
# consistent even while heartbeats are being written.
set -euo pipefail

PROJECT_DIR="/home/nesa/projects/sbid-server"
BACKUP_DIR="$PROJECT_DIR/data/backups"
OFFSITE_DIR="/mnt/c/Users/nesa/OneDrive/SBID-backups"
KEEP_DAYS=14

STAMP=$(date +%Y%m%d-%H%M%S)
NAME="sbid-$STAMP.db"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

mkdir -p "$BACKUP_DIR"

# 1. Consistent backup made inside the container (same locking as the server)
docker exec sbid-api python -c "
import sqlite3
src = sqlite3.connect('/app/data/sbid.db')
dst = sqlite3.connect('/app/data/backups/$NAME')
src.backup(dst)
dst.close()
src.close()
"

# 2. Verify the backup before trusting it
RESULT=$(sqlite3 "$BACKUP_DIR/$NAME" "PRAGMA integrity_check;")
if [ "$RESULT" != "ok" ]; then
    log "ERROR: integrity check failed for $NAME: $RESULT"
    exit 1
fi
log "Backup OK: $BACKUP_DIR/$NAME ($(stat -c %s "$BACKUP_DIR/$NAME") bytes)"

# 3. Off-PC copy to personal OneDrive
if [ -d "/mnt/c/Users/nesa/OneDrive" ]; then
    mkdir -p "$OFFSITE_DIR"
    cp "$BACKUP_DIR/$NAME" "$OFFSITE_DIR/"
    find "$OFFSITE_DIR" -name 'sbid-*.db' -mtime +"$KEEP_DAYS" -delete
    log "Copied to OneDrive: $OFFSITE_DIR/$NAME"
else
    log "WARNING: OneDrive folder not found, off-PC copy skipped"
fi

# 4. Keep only the last 14 days locally
find "$BACKUP_DIR" -name 'sbid-*.db' -mtime +"$KEEP_DAYS" -delete

log "Done"
