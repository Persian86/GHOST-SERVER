#!/usr/bin/env bash
# One-tap "Update Ghost" from the admin page.
#
#   sudo bash tools_build/updater.sh install    set it up once (a systemd path unit)
#   sudo bash tools_build/updater.sh run        update now (what the button triggers)
#
# Ghost Server runs in Docker and can't update itself. The admin page's Update button
# writes /opt/ghost/ghost-server/update_request (the container's /data); systemd sees the
# file and runs this script as root, which:
#   1. pulls the newest code into /opt/ghost/src,
#   2. copies the Home Assistant integration across and restarts Home Assistant, only when
#      it changed,
#   3. rebuilds and restarts Ghost Server.
# Progress goes to /opt/ghost/ghost-server/update_status.json, which the admin page shows.
# It only ever runs these fixed steps: the request file's contents are ignored.
set -euo pipefail

GHOST_DIR=${GHOST_DIR:-/opt/ghost}
SRC="$GHOST_DIR/src"
DATA="$GHOST_DIR/ghost-server"
STATUS="$DATA/update_status.json"
REQUEST="$DATA/update_request"
BUILT=/var/lib/ghost-update/built     # the commit the running Ghost was built from (root only)

status() {   # state, message
    # $DATA is the container's /data: anything there could be a planted symlink. Write in a root-only
    # temp file and rename it over the status file (a rename replaces a link, never follows it).
    local sha tmp; sha=$(git -c safe.directory="$SRC" -C "$SRC" rev-parse --short HEAD 2>/dev/null || echo "?")
    tmp=$(mktemp /run/ghost-update-status.XXXXXX)
    printf '{"state":"%s","message":"%s","version":"%s","at":%s}\n' "$1" "$2" "$sha" "$(date +%s)" > "$tmp"
    chmod 644 "$tmp"
    mv -fT "$tmp" "$STATUS"
}

install_unit() {
    local me; me=$(readlink -f "$0")
    install -m 755 "$me" /usr/local/sbin/ghost-update
    cat > /etc/systemd/system/ghost-update.path <<UNIT
[Unit]
Description=Watch for Ghost's Update button
[Path]
PathExists=$REQUEST
Unit=ghost-update.service
[Install]
WantedBy=multi-user.target
UNIT
    cat > /etc/systemd/system/ghost-update.service <<UNIT
[Unit]
Description=Update Ghost (server + Home Assistant integration)
[Service]
Type=oneshot
Environment=GHOST_DIR=$GHOST_DIR
ExecStart=/usr/local/sbin/ghost-update run
UNIT
    systemctl daemon-reload
    systemctl enable --now ghost-update.path
    status idle "Update button ready"
    echo "One-tap update is on. Press Update Ghost on the admin page."
}

run_update() {
    rm -f "$REQUEST"
    status running "Downloading the newest version…"
    git config --global --add safe.directory "$SRC" 2>/dev/null || true
    local before after
    before=$(git -C "$SRC" rev-parse HEAD)
    if ! git -C "$SRC" pull --rebase --quiet; then
        status failed "Couldn't download the update (git pull failed)."
        exit 1
    fi
    after=$(git -C "$SRC" rev-parse HEAD)
    local comp_src="$SRC/homeassistant/custom_components/ghost" comp_dst="$GHOST_DIR/homeassistant/custom_components/ghost"
    if [ -d "$comp_src" ] && [ -d "$GHOST_DIR/homeassistant" ] && ! diff -rq -x __pycache__ "$comp_src" "$comp_dst" >/dev/null 2>&1; then
        status running "Updating the Home Assistant integration…"
        mkdir -p "$comp_dst"
        cp -r "$comp_src/." "$comp_dst/"
        docker restart homeassistant >/dev/null || true
    fi
    # Up to date only if the running Ghost was built from this code. A pull done by hand (or a
    # rebuild that failed last time) leaves new code downloaded but not running.
    local built=""; [ -r "$BUILT" ] && built=$(cat "$BUILT")
    if [ "$before" = "$after" ] && [ "$built" = "$after" ] && [ "${FORCE:-}" != 1 ]; then
        status done "Already up to date."
        exit 0
    fi
    status running "Rebuilding Ghost Server (about a minute)…"
    cd "$GHOST_DIR"
    if docker compose up -d --build ghost-server >/var/log/ghost-update.log 2>&1; then
        mkdir -p "$(dirname "$BUILT")" && echo "$after" > "$BUILT"
        status done "Updated."
    else
        status failed "The rebuild failed; see /var/log/ghost-update.log on the AI PC."
    fi
}

case "${1:-}" in
    install) install_unit ;;
    run) run_update ;;
    *) echo "usage: $0 install|run" >&2; exit 2 ;;
esac
