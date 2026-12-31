# Passkey sign-in for the admin page

Sign in with your phone's fingerprint. On the PC you scan a QR code with the phone; Bluetooth must be on
for both, because it proves the phone is next to the PC, and both need internet. The admin password and
6-digit code keep working as the fallback.

Passkeys only work at a **named HTTPS address with a trusted certificate**, not at `192.168.…`. This gives the
admin page one that works **only at home**: the name points to the AI PC's home address, nothing is opened
on the router, and the Cloudflare tunnel still refuses the admin page. The Ghost apps aren't affected: they
connect by address and keep Ghost's own pinned certificate.

## Set up (once)

1. **Update Ghost Server** so it has this feature.
2. **DNS record:** Cloudflare → your domain → DNS → Add record. Type **A**, name `home`, address = the AI PC's home
   address, proxy **off** (grey cloud, "DNS only"). A public record with a home address is harmless, but it
   does show that address to anyone who looks the name up.
3. **API token:** Cloudflare → My Profile → API Tokens → Create Token → *Edit zone DNS*, limited to this one domain.
4. **Certificate**, on the AI PC (it asks for the address, an email and the token):
   `sudo bash /opt/ghost/src/tools_build/passkey_cert.sh install`
5. Open `https://home.<your domain>:8781` on the PC. There should be no certificate warning.
   Sign in, then Security → **Passkeys → Add my phone**, and scan the QR code.
6. Add a second one (a security key or the PC), sign out, and try each.

If the address doesn't open, the router or ad blocker may be dropping public names that point to home
addresses ("DNS rebinding protection"). Allow `home.<your domain>` there, or add a local DNS rewrite for it.

## How it behaves

- Adding or removing a passkey asks for the password and code again, and alerts the owner's phone.
- Once there's a passkey, signing in with the password sends an alert, because that should now be rare.
- Too many wrong passwords still lock password sign-in for 15 minutes. A passkey works during that time.
- Passkeys belong to the exact address they were made on. Changing the name or port means adding them again.
- They're left out of settings backups, like the password and two-step login.
- The certificate is checked daily and renewed 30 days before it runs out. The Passkeys card warns when fewer than 14 days
  are left. To check by hand: `systemctl status ghost-passkey-cert`.
- To take it all out: remove the passkeys, then `sudo systemctl disable --now ghost-passkey-cert.timer`.
