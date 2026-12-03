#!/usr/bin/env bash
# One time: make the key that signs room screen firmware, for GitHub to use.
#
#   sudo bash tools_build/make_firmware_key.sh
#
# Screens only install over-the-air updates signed with this key. GitHub keeps it as the
# secret GHOST_FW_SIGNING_KEY and signs every build; a copy stays here, readable by root only,
# in case it's ever needed again (without it, screens need one more USB install to trust a new
# key). Nothing is uploaded by this script: you paste the key into GitHub yourself.
set -euo pipefail
KEY=/root/ghost-firmware-signing-key.pem
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
if [ -e "$KEY" ]; then
    echo "A key already exists at $KEY (not replaced)."
else
    umask 077
    openssl genrsa -out "$KEY" 3072 2>/dev/null
    echo "New firmware signing key saved at $KEY (root only)."
fi
cat <<MSG

Now add it to GitHub, once:
  1. Open https://github.com/Persian86/GHOST-SERVER/settings/secrets/actions/new
  2. Name:   GHOST_FW_SIGNING_KEY
  3. Secret: everything between the two lines below, including the BEGIN and END lines
  4. Press "Add secret", then clear this terminal (type: clear)

---------------------------------------------------------------------------------
MSG
cat "$KEY"
echo "---------------------------------------------------------------------------------"
