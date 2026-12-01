#!/usr/bin/env bash
# Read-only security check of the Ghost AI PC (Pop!_OS). Changes nothing.
#   sudo bash /opt/ghost/src/tools_build/security_check.sh | tee ~/ghost-security.txt
# It prints settings and states, never passwords, keys or file contents with secrets.
set -u
section() { printf '\n===== %s =====\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }

section "System"
. /etc/os-release 2>/dev/null; echo "OS: ${PRETTY_NAME:-?}  kernel: $(uname -r)  up: $(uptime -p)"
[ -f /var/run/reboot-required ] && echo "REBOOT REQUIRED" || echo "No reboot pending"
[ "$(id -u)" = 0 ] || echo "(not run with sudo: some checks below are incomplete)"

section "Updates"
apt list --upgradable 2>/dev/null | grep -v '^Listing' | wc -l | xargs echo "Packages with updates:"
apt list --upgradable 2>/dev/null | grep -i -- '-security' | wc -l | xargs echo "  of which security:"
dpkg -s unattended-upgrades >/dev/null 2>&1 && echo "unattended-upgrades: installed" || echo "unattended-upgrades: NOT installed"
grep -hs 'APT::Periodic::Unattended-Upgrade' /etc/apt/apt.conf.d/* | head -2
have fwupdmgr && echo "Firmware updates: $(fwupdmgr get-updates --no-unreported-check 2>/dev/null | grep -c 'Update Version' || true)"
have flatpak && echo "Flatpak updates: $(flatpak remote-ls --updates 2>/dev/null | wc -l)"

section "Firewall"
if have ufw; then ufw status verbose 2>&1 | head -40; else echo "ufw not installed"; fi
have nft && echo "nftables rules: $(nft list ruleset 2>/dev/null | grep -c 'accept\|drop\|reject')"
echo "Docker adds its own iptables rules: $(iptables -S 2>/dev/null | grep -c DOCKER) DOCKER lines"

section "Listening network ports (not localhost)"
ss -tulpnH 2>/dev/null | awk '{print $1, $5, $7}' | grep -v -E ' (127\.[0-9.]+|\[::1\]|::1):' | sort -u

section "SSH"
if systemctl is-active --quiet ssh 2>/dev/null || systemctl is-active --quiet sshd 2>/dev/null; then
  echo "SSH server: running"
  have sshd && sshd -T 2>/dev/null | grep -E '^(port|permitrootlogin|passwordauthentication|kbdinteractiveauthentication|pubkeyauthentication|permitemptypasswords|x11forwarding|maxauthtries|allowusers|allowgroups) '
  for d in /home/*/.ssh /root/.ssh; do [ -f "$d/authorized_keys" ] && echo "$d/authorized_keys: $(grep -c . "$d/authorized_keys") key(s)"; done
else echo "SSH server: not running"; fi
have fail2ban-client && fail2ban-client status 2>/dev/null | head -3 || echo "fail2ban: not installed"

section "Accounts"
echo "Login users: $(awk -F: '$3>=1000 && $3<65000 && $7!~/nologin|false/ {print $1}' /etc/passwd | xargs)"
echo "UID 0 accounts: $(awk -F: '$3==0 {print $1}' /etc/passwd | xargs)"
echo "sudo/admin group: $(getent group sudo adm admin 2>/dev/null | cut -d: -f1,4 | xargs)"
echo "Docker group (root-equivalent): $(getent group docker | cut -d: -f4)"
grep -rhs 'NOPASSWD' /etc/sudoers /etc/sudoers.d/ | grep -v '^#' | sed 's/^/NOPASSWD rule: /'
for u in $(awk -F: '$3>=1000 && $3<65000 {print $1}' /etc/passwd); do
  st=$(passwd -S "$u" 2>/dev/null | awk '{print $2}'); [ "$st" = "NP" ] && echo "User $u has NO password"
done
grep -hs -E '^\s*(AutomaticLoginEnable|AutomaticLogin)\s*=' /etc/gdm3/custom.conf /etc/gdm3/daemon.conf | sed 's/^/Desktop: /'
grep -hs -E '^\s*autologin-user' /etc/lightdm/*.conf | sed 's/^/Desktop: /'
have gsettings && echo "Screen lock: $(sudo -u "${SUDO_USER:-${USER:-root}}" gsettings get org.gnome.desktop.screensaver lock-enabled 2>/dev/null)"

section "Remote access services"
for s in cockpit.socket cockpit xrdp gnome-remote-desktop vncserver x11vnc smbd nmbd avahi-daemon cups rpcbind nfs-server tailscaled; do
  st=$(systemctl is-active "$s" 2>/dev/null); [ "$st" = active ] && echo "$s: active"
done
[ -f /etc/cockpit/disallowed-users ] && echo "Cockpit disallowed users: $(grep -v '^#' /etc/cockpit/disallowed-users | xargs)"

section "Docker"
if have docker; then
  docker version --format 'Docker {{.Server.Version}}' 2>/dev/null
  docker ps --format '{{.Names}}|{{.Image}}|{{.Status}}' 2>/dev/null | while IFS='|' read -r n i st; do
    info=$(docker inspect --format '{{.HostConfig.NetworkMode}} privileged={{.HostConfig.Privileged}} user={{.Config.User}} restart={{.HostConfig.RestartPolicy.Name}}' "$n" 2>/dev/null)
    echo "$n  ($i, $st)  $info"
  done
  [ -S /var/run/docker.sock ] && echo "docker.sock: $(stat -c '%U:%G %a' /var/run/docker.sock)"
  grep -hs -E '"(hosts|tls|userns-remap|live-restore|no-new-privileges)"' /etc/docker/daemon.json | sed 's/^/daemon.json: /'
else echo "Docker not installed"; fi

section "Ghost data folder permissions"
for p in /opt/ghost /opt/ghost/ghost-server /opt/ghost/homeassistant /opt/ghost/src; do
  [ -e "$p" ] && echo "$p: $(stat -c '%U:%G %a' "$p")"
done
find /opt/ghost -maxdepth 3 \( -name '*.json' -o -name '*.yaml' -o -name '*.env' -o -name 'secrets*' \) -perm -o+r -type f 2>/dev/null \
  | grep -v '/src/' | head -15 | sed 's/^/World-readable config: /'

section "Disk and boot"
lsblk -o NAME,FSTYPE,SIZE,MOUNTPOINT 2>/dev/null | grep -E 'crypt|LUKS|/ *$|/home' | head
lsblk -f 2>/dev/null | grep -q crypto_LUKS && echo "Disk encryption: LUKS present" || echo "Disk encryption: none found"
have mokutil && mokutil --sb-state 2>/dev/null
df -h / /opt 2>/dev/null | tail -n +2

section "Recent login failures"
journalctl -q --since '-7 days' -u ssh -u sshd 2>/dev/null | grep -ci 'failed password\|invalid user' | xargs echo "SSH failed logins (7 days):"
journalctl -q --since '-7 days' 2>/dev/null | grep -i 'cockpit' | grep -ci 'authentication failed\|login failed' | xargs echo "Cockpit failed logins (7 days):"
last -n 8 -w 2>/dev/null | head -9

section "Done"
echo "Nothing was changed. Send this output to Claude to review."
