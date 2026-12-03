#!/bin/sh
# Ghost Server starts as root only long enough to make sure its data folder belongs to the
# "ghost" user, then runs as that user: if Ghost were ever broken into, the intruder would not
# be root inside the container. Ports 8780/8781 don't need root.
set -e
DATA=${GHOST_DATA:-/data}
if [ "$(id -u)" = 0 ]; then
    mkdir -p "$DATA"
    # Only what isn't Ghost's already (fast after the first start). -h: never follow a link.
    find "$DATA" -xdev ! -user ghost -exec chown -h ghost:ghost {} + 2>/dev/null || true
    exec gosu ghost "$@"
fi
exec "$@"
