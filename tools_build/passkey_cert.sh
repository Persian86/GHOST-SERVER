#!/usr/bin/env bash
# The trusted certificate for the admin page's passkey address (docs/PASSKEYS.md).
#
#   sudo bash tools_build/passkey_cert.sh install    set it up once; checks for renewal every day after that
#   sudo bash tools_build/passkey_cert.sh run        get or renew it now (what the daily timer does)
#
# lego asks Let's Encrypt for the certificate and proves the domain is yours with a temporary DNS record
# through your Cloudflare API token, so nothing at home is opened to the internet. The token stays in
# /opt/ghost/passkey-cert.env (root only) and Ghost Server never sees it.
set -euo pipefail

GHOST_DIR=${GHOST_DIR:-/opt/ghost}
ENV_FILE="$GHOST_DIR/passkey-cert.env"
STORE="$GHOST_DIR/passkey-cert"              # lego's own folder; not inside the container's /data
IMAGE=goacme/lego:v5.6.0
CONTAINER=ghost-server

[ "$(id -u)" = 0 ] || { echo "Run it with sudo." >&2; exit 1; }

run() {
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    install -d -m 700 "$STORE"
    export CF_DNS_API_TOKEN                  # by name below, so the token isn't in the process list
    # /certs, not /lego: in this image /lego is the program itself
    docker run --rm --env CF_DNS_API_TOKEN -v "$STORE:/certs" "$IMAGE" \
        run --accept-tos --email "$EMAIL" --dns cloudflare --dns.resolvers 1.1.1.1:53 \
        --domains "$DOMAIN" --path /certs --renew-days 30
    local crt="$STORE/certificates/$DOMAIN.crt" key="$STORE/certificates/$DOMAIN.key"
    [ -s "$crt" ] && [ -s "$key" ] || { echo "No certificate was made." >&2; exit 1; }
    # Written from inside the container as its own user, so nothing in /data can point root elsewhere.
    local f
    for f in key crt; do
        docker exec -i -u ghost "$CONTAINER" sh -c \
            "umask 077 && mkdir -p /data/tls && cat > /data/tls/site.$f.new && mv -f /data/tls/site.$f.new /data/tls/site.$f" \
            < "$STORE/certificates/$DOMAIN.$f"
    done
    echo "The certificate for $DOMAIN is in place. Ghost picks it up by itself."
}

ask() {
    local domain email token
    read -rp "Passkey address (e.g. home.example.com): " domain
    read -rp "Email for Let's Encrypt: " email
    read -rsp "Cloudflare API token (Zone / DNS / Edit, this domain only): " token; echo
    [[ "$domain" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || { echo "That isn't a plain domain name." >&2; exit 1; }
    [[ "$email" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$ ]] || { echo "That isn't an email address." >&2; exit 1; }
    [[ "$token" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "That isn't an API token." >&2; exit 1; }
    (umask 077 && printf 'DOMAIN=%s\nEMAIL=%s\nCF_DNS_API_TOKEN=%s\n' "$domain" "$email" "$token" > "$ENV_FILE")
    chmod 600 "$ENV_FILE"
}

install_timer() {
    local again=n
    if [ -s "$ENV_FILE" ]; then              # a second try needn't ask for everything again
        read -rp "Use the address, email and token you entered before? [Y/n] " again
        again=${again:-y}
    fi
    [[ "$again" =~ ^[Yy] ]] || ask
    run
    install -m 755 "$(readlink -f "$0")" /usr/local/sbin/ghost-passkey-cert
    cat > /etc/systemd/system/ghost-passkey-cert.service <<UNIT
[Unit]
Description=Renew the certificate for Ghost's passkey address
After=docker.service network-online.target
Wants=network-online.target
[Service]
Type=oneshot
Environment=GHOST_DIR=$GHOST_DIR
ExecStart=/usr/local/sbin/ghost-passkey-cert run
UNIT
    cat > /etc/systemd/system/ghost-passkey-cert.timer <<UNIT
[Unit]
Description=Daily check of Ghost's passkey certificate
[Timer]
OnCalendar=daily
RandomizedDelaySec=2h
Persistent=true
[Install]
WantedBy=timers.target
UNIT
    systemctl daemon-reload
    systemctl enable --now ghost-passkey-cert.timer
    echo "Done. Open https://$DOMAIN:8781"
}

case "${1:-}" in
    install) install_timer ;;
    run) run ;;
    *) echo "usage: $0 install|run" >&2; exit 2 ;;
esac
