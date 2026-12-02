#!/usr/bin/env bash
# Nightly backup of Ghost's data on the AI PC.
#
#   sudo bash tools_build/backup.sh            take a backup now
#   sudo bash tools_build/backup.sh install    run it every night at 3:17 (systemd timer)
#   sudo bash tools_build/backup.sh list       show the backups kept
#
# What goes in: Ghost's database (copied safely while Ghost is running), documents
# and settings in /opt/ghost/ghost-server, Home Assistant's configuration (not its
# history database, which can be huge — HA keeps its own backups), the compose and
# go2rtc files and .env. Big re-downloadable model caches are left out.
#
# Where: /var/backups/ghost (root only), the newest 14 kept. Set COPY_TO to a
# mounted folder (a NAS share or USB drive) to keep a second copy off this PC:
#   echo 'COPY_TO=/mnt/nas/ghost-backups' | sudo tee /etc/default/ghost-backup
#
# Restore: stop Ghost, untar over /opt/ghost (tar -xzf FILE -C /opt/ghost), start Ghost.
set -euo pipefail

GHOST_DIR=${GHOST_DIR:-/opt/ghost}
BACKUP_DIR=${BACKUP_DIR:-/var/backups/ghost}
KEEP=${KEEP:-14}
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
    list) ls -lh "$BACKUP_DIR" 2>/dev/null || echo "No backups yet"; exit ;;
esac

[ -d "$GHOST_DIR" ] || { echo "No Ghost folder at $GHOST_DIR" >&2; exit 1; }
umask 077
mkdir -p "$BACKUP_DIR"
stamp=$(date +%Y-%m-%d_%H%M)
work=$(mktemp -d); trap 'rm -rf "$work" "$work.tar"' EXIT

# A consistent copy of each SQLite database, even mid-write.
dbs=()
while IFS= read -r -d '' db; do
    rel=${db#"$GHOST_DIR"/}
    mkdir -p "$work/$(dirname "$rel")"
    python3 - "$db" "$work/$rel" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
    dbs+=("--exclude=./$rel" "--exclude=./$rel-wal" "--exclude=./$rel-shm" "--exclude=./$rel-journal")
done < <(find "$GHOST_DIR/ghost-server" -maxdepth 2 -name '*.db' -type f -print0 2>/dev/null)

items=()
for p in ghost-server homeassistant go2rtc.yaml docker-compose.yml docker-compose.camera.yml .env; do
    [ -e "$GHOST_DIR/$p" ] && items+=("./$p")
done

out="$BACKUP_DIR/ghost-$stamp.tar.gz"
tar -cf "$work.tar" \
    --exclude='./homeassistant/home-assistant_v2.db*' --exclude='./homeassistant/backups' \
    --exclude='./homeassistant/tts' --exclude='./homeassistant/*.log*' \
    --exclude='./ghost-server/models' --exclude='./ghost-server/cache' --exclude='./ghost-server/*/cache' \
    --exclude='*/__pycache__' "${dbs[@]}" \
    -C "$GHOST_DIR" "${items[@]}"
tar -rf "$work.tar" -C "$work" .                 # the safe database copies
gzip -c "$work.tar" > "$out.part"; rm -f "$work.tar"
mv "$out.part" "$out"
tar -tzf "$out" >/dev/null                       # readable end to end
echo "Saved $(du -h "$out" | cut -f1) to $out"
# Ghost's daily health check reads this to know the backups are running.
date +%s > "$GHOST_DIR/ghost-server/last_backup" 2>/dev/null || true

# Keep the newest $KEEP.
ls -1t "$BACKUP_DIR"/ghost-*.tar.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f

if [ -n "$COPY_TO" ]; then
    if [ -d "$COPY_TO" ] && [ -w "$COPY_TO" ]; then
        cp "$out" "$COPY_TO/" && echo "Copied to $COPY_TO"
        ls -1t "$COPY_TO"/ghost-*.tar.gz | tail -n +$((KEEP + 1)) | xargs -r rm -f
    else
        echo "Off-PC copy skipped: $COPY_TO isn't mounted or writable" >&2
        exit 2
    fi
fi
