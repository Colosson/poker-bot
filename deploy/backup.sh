#!/bin/sh
# PostgreSQL client worker. All recovery drills use a new, uniquely named database.
set -eu
umask 077
export TZ=UTC
backup_dir=${BACKUP_DIR:-/backups}

backup_and_verify() (
    set -eu
    day=$(date -u +%Y-%m-%d)
    archive="$backup_dir/poker-$day.dump"
    if [ -f "$archive" ] && [ -f "$archive.verified" ]; then
        return 0
    fi
    work=$(mktemp -d "$backup_dir/.run.XXXXXX")
    probe="poker_check_$(date -u +%Y%m%d%H%M%S)_$$"
    created=false
    cleanup() {
        if [ "$created" = true ]; then
            dropdb --maintenance-db=postgres "$probe" || true
        fi
        rm -f "$work/archive" "$work/data.sql" "$work/verified"
        rmdir "$work"
    }
    trap cleanup EXIT
    # Wait for the application schema before archiving the first installation.
    psql -Xq -v ON_ERROR_STOP=1 -c 'SELECT 1 FROM poker_events LIMIT 1' >/dev/null
    pg_dump --format=custom --no-owner --no-acl --file="$work/archive"
    pg_restore --data-only --table=poker_events --file="$work/data.sql" "$work/archive"
    expected=$(awk '/^COPY .*poker_events .* FROM stdin;$/ {copy=1;next} /^\\\.$/ {copy=0} copy {n++} END {print n+0}' "$work/data.sql")
    createdb --maintenance-db=postgres "$probe"
    created=true
    pg_restore --exit-on-error --single-transaction --no-owner --no-acl --dbname="$probe" "$work/archive"
    actual=$(psql -XAt --dbname="$probe" -v ON_ERROR_STOP=1 -c 'SELECT count(*) FROM poker_events')
    if [ "$actual" != "$expected" ]; then
        echo "restore mismatch: expected=$expected restored=$actual" >&2
        exit 1
    fi
    dropdb --maintenance-db=postgres "$probe"
    created=false
    printf '%s events=%s sha256=%s\n' "$(date -u +%FT%TZ)" "$actual" "$(sha256sum "$work/archive" | cut -d' ' -f1)" >"$work/verified"
    mv "$work/archive" "$archive"
    mv "$work/verified" "$archive.verified"
    echo "Restore verified: $(cat "$archive.verified")"
    # Names sort by ISO date. Retain exactly the latest seven verified dates.
    ls -1 "$backup_dir"/poker-????-??-??.dump.verified | sort -r | tail -n +8 |
        while IFS= read -r old; do rm -f "$old" "${old%.verified}"; done
)

if [ "${1:-}" = "--once" ]; then
    backup_and_verify
    exit
fi
while true; do
    # A failed verification never publishes an archive or suppresses a retry.
    if "$0" --once; then sleep 300; else sleep 60; fi
done
