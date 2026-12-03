#!/usr/bin/env bash
# Makes Ghost's permanent Android app signing key (one key for the tablet, hub and phone apps).
# Run once on the AI PC. Keep ghost-app-key.p12 and its password somewhere safe and offline:
# if it's lost, every device needs a one-time uninstall/reinstall to take a new key.
# Never commit it, never paste the key itself into chat.
set -euo pipefail
OUT="${1:-$HOME/ghost-keys}"
mkdir -p "$OUT"; chmod 700 "$OUT"
P12="$OUT/ghost-app-key.p12"
if [ -e "$P12" ]; then echo "$P12 already exists; not overwriting it."; exit 1; fi
command -v keytool >/dev/null || { echo "keytool not found: sudo apt install -y openjdk-17-jre-headless"; exit 1; }
read -rsp "Choose a password for the app key (12+ characters): " PW; echo
read -rsp "Same password again: " PW2; echo
[ "$PW" = "$PW2" ] && [ ${#PW} -ge 12 ] || { echo "Passwords differ or are too short."; exit 1; }
export PW
keytool -genkeypair -storetype PKCS12 -keystore "$P12" -alias ghost -keyalg RSA -keysize 4096 \
  -validity 36500 -dname "CN=Ghost Apps, O=Ghost, C=AU" -storepass:env PW -keypass:env PW
chmod 600 "$P12"
base64 -w0 "$P12" > "$OUT/ghost-app-key.b64"; chmod 600 "$OUT/ghost-app-key.b64"
echo
echo "Done. Certificate fingerprint (safe to share):"
keytool -list -keystore "$P12" -storepass:env PW -alias ghost | grep -i "SHA-256\|fingerprint" || true
cat <<MSG

Next, in each of the three app repositories on GitHub
(Ghost-Tablet-Agent, ghost-tablet-hub-master-bedroom, Ghost-Android-Mobile-Agent):
  Settings -> Secrets and variables -> Actions -> New repository secret
    GHOST_APP_KEYSTORE_B64      = the contents of $OUT/ghost-app-key.b64
    GHOST_APP_KEYSTORE_PASSWORD = the password you just chose
Or, if the GitHub CLI is signed in on this PC, for each repo:
  gh secret set GHOST_APP_KEYSTORE_B64 -R Persian86/<repo> < $OUT/ghost-app-key.b64
  gh secret set GHOST_APP_KEYSTORE_PASSWORD -R Persian86/<repo>     (it asks for the password)
Copy the .b64 file with:   xclip -sel clip < $OUT/ghost-app-key.b64   (or open it in a text editor)
MSG
