#!/usr/bin/env bash
# Nightly backup of Ghost's data on the AI PC.
#
#   sudo bash tools_build/backup.sh            take a backup now
#   sudo bash tools_build/backup.sh install    run it every night at 3:17 (systemd timer)
#   sudo bash tools_build/backup.sh list       show the backups kept
#
# Two kinds, each rotating so the space used stays the same:
#   daily    every night, the newest 7 kept (the 8th oldest is deleted)
#   monthly  the first backup of each month is also a FULL one (Home Assistant's history
#            database too), kept in monthly/, the newest 6 kept
#
# What goes in: Ghost's database (copied safely while Ghost is running), documents
# and settings in /opt/ghost/ghost-server, Home Assistant's configuration (not its
# history database, which can be huge — HA keeps its own backups), the compose and
# go2rtc files and .env. The key that unlocks face and voice prints is left out on purpose (a backup
# can't identify anyone; re-add people after restoring on another machine). Big re-downloadable model caches are left out.
#
# Where: /var/backups/ghost and /var/backups/ghost/monthly (root only). Set COPY_TO to a
# mounted folder (a NAS share or USB drive) to keep a second copy off this PC:
#   echo 'COPY_TO=/mnt/nas/ghost-backups' | sudo tee /etc/default/ghost-backup
#
# Restore: stop Ghost, untar over /opt/ghost (tar -xzf FILE -C /opt/ghost), start Ghost.
set -euo pipefail

GHOST_DIR=${GHOST_DIR:-/opt/ghost}
BACKUP_DIR=${BACKUP_DIR:-/var/backups/ghost}
KEEP=${KEEP:-7}
KEEP_MONTHLY=${KEEP_MONTHLY:-6}
[ -r /etc/default/ghost-backup ] && . /etc/default/ghost-backup
COPY_TO=${COPY_TO:-}

install_timer() {
    local me; me=$(readlink -f "$0")
    install -m 755 "$me" /usr/local/sbin/ghost-backup
    cat > /etc/systemd/system/ghost-backup.service <<EOF
[Unit]
Description=Back up Ghost's data
[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
Environment=GHOST_DIR=$GHOST_DIR
ExecStart=/usr/local/sbin/ghost-backup
EOF
    cat > /etc/systemd/system/ghost-backup.timer <<EOF
[Unit]
Description=Back up Ghost's data every night
[Timer]
OnCalendar=*-*-* 03:17
Persistent=true
RandomizedDelaySec=10m
[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable --now ghost-backup.timer
    echo "Nightly backup on. Next run:"; systemctl list-timers ghost-backup.timer --no-pager | sed -n 2p
}

case "${1:-}" in
    install) install_timer; exit ;;
    list) echo "Daily (newest $KEEP kept):"; ls -lh "$BACKUP_DIR"/ghost-*.tar.gz 2>/dev/null || echo "  none yet"
          echo "Monthly full (newest $KEEP_MONTHLY kept):"; ls -lh "$BACKUP_DIR"/monthly/ghost-full-*.tar.gz 2>/dev/null || echo "  none yet"
          du -sh "$BACKUP_DIR" 2>/dev/null; exit ;;
esac

[ -d "$GHOST_DIR" ] || { echo "No Ghost folder at $GHOST_DIR" >&2; exit 1; }
umask 077
mkdir -p "$BACKUP_DIR"
stamp=$(date +%Y-%m-%d_%H%M)
month=$(date +%Y-%m)

# make_backup OUT FULL: FULL=1 also takes Home Assistant's history database (big; monthly only).
make_backup() {
local out=$1 full=$2
local work; work=$(mktemp -d)

# A consistent copy of each SQLite database, even mid-write.
dbs=()
while IFS= read -r -d '' db; do
    rel=${db#"$GHOST_DIR"/}
    mkdir -p "$work/$(dirname "$rel")"
    if ! python3 - "$db" "$work/$rel" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
    then
        # not a readable database right now: keep the file as it is rather than lose the backup
        echo "Couldn't copy $rel safely; saving it as a plain file" >&2
        rm -f "$work/$rel"; continue
    fi
    dbs+=("--exclude=./$rel" "--exclude=./$rel-wal" "--exclude=./$rel-shm" "--exclude=./$rel-journal")
done < <({ find "$GHOST_DIR/ghost-server" -maxdepth 2 -name '*.db' -type f -print0 2>/dev/null
            [ "$full" = 1 ] && find "$GHOST_DIR/homeassistant" -maxdepth 1 -name 'home-assistant_v2.db' -type f -print0 2>/dev/null; } )

items=()
for p in ghost-server homeassistant go2rtc.yaml docker-compose.yml docker-compose.camera.yml .env; do
    [ -e "$GHOST_DIR/$p" ] && items+=("./$p")
done

local history=(--exclude='./homeassistant/home-assistant_v2.db*')
[ "$full" = 1 ] && history=(--exclude='./homeassistant/home-assistant_v2.db-*')
tar -cf "$work.tar" \
    "${history[@]}" --exclude='./homeassistant/backups' \
    --exclude='./homeassistant/tts' --exclude='./homeassistant/*.log*' \
    --exclude='./ghost-server/recognition.key' --exclude='./ghost-server/models' --exclude='./ghost-server/cache' --exclude='./ghost-server/*/cache' \
    --exclude='*/__pycache__' "${dbs[@]}" \
    -C "$GHOST_DIR" "${items[@]}"
tar -rf "$work.tar" -C "$work" .                 # the safe database copies
gzip -c "$work.tar" > "$out.part"; rm -rf "$work.tar" "$work"
mv "$out.part" "$out"
tar -tzf "$out" >/dev/null                       # readable end to end
echo "Saved $(du -h "$out" | cut -f1) to $out"
}

out="$BACKUP_DIR/ghost-$stamp.tar.gz"
make_backup "$out" 0
monthly=""
if ! ls "$BACKUP_DIR"/monthly/ghost-full-"$month"-*.tar.gz >/dev/null 2>&1; then
    mkdir -p "$BACKUP_DIR/monthly"
    monthly="$BACKUP_DIR/monthly/ghost-full-$stamp.tar.gz"
    make_backup "$monthly" 1
    ls -1t "$BACKUP_DIR"/monthly/ghost-full-*.tar.gz | tail -n +$((KEEP_MONTHLY + 1)) | xargs -r rm -f
fi
# Ghost's daily health check reads this to know the backups are running.
date +%s > "$GHOST_DIR/ghost-server/last_backup" 2>/dev/null || true

# Keep the newest $KEEP.
ls -1t "$BACKUP_DIR"/ghost-*.tar.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f

if [ -n "$COPY_TO" ]; then
    if [ -d "$COPY_TO" ] && [ -w "$COPY_TO" ]; then
        cp "$out" "$COPY_TO/" && echo "Copied to $COPY_TO"
        ls -1t "$COPY_TO"/ghost-*.tar.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f
        if [ -n "$monthly" ]; then
            mkdir -p "$COPY_TO/monthly" && cp "$monthly" "$COPY_TO/monthly/"
            ls -1t "$COPY_TO"/monthly/ghost-full-*.tar.gz | tail -n +$((KEEP_MONTHLY + 1)) | xargs -r rm -f
        fi
    else
        echo "Off-PC copy skipped: $COPY_TO isn't mounted or writable" >&2
        exit 2
    fi
fi
