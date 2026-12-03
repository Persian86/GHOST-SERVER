# Ghost away from home (Cloudflare Tunnel)

When the Ghost phone app can't reach the home server, it uses `https://<your domain>` instead.
`cloudflared` on the AI PC connects *out* to Cloudflare, so there are no open ports on the router or Firewalla.

Three layers keep it locked down:

1. **Cloudflare Access** lets a request through only if it carries the service token's two headers.
   Only the phones listed on the admin page get the token, and only while they're at home.
2. **Ghost's tunnel guard** (`ghost_server/away.py`) applies to anything that arrived through Cloudflare.
   It allows the health check, Ghost's own signed camera and picture links (`/cam/…`, `/files/…`), and
   `/api/v1/…` with the device key of an allowed phone. Everything else is refused, even if Cloudflare
   were misconfigured: the admin page, pairing, other devices, Frigate and Home Assistant.
3. **The device key** on every request, as at home.

## Set up (once)

1. **Domain on Cloudflare:** the domain shows **Active** in the Cloudflare dashboard.
2. **Tunnel:** go to Zero Trust → **Networks → Tunnels → Create a tunnel** and choose **Cloudflared**. Name it `ghost` and copy the
   token from the docker command it shows (the long string after `--token`). On the AI PC:
   `echo 'TUNNEL_TOKEN=<the token>' | sudo tee /opt/ghost/cloudflared.env >/dev/null && sudo chmod 600 /opt/ghost/cloudflared.env`
3. **Public hostname:** in the tunnel's **Public Hostname** tab, set Subdomain empty, Domain `<your domain>`, Service `HTTPS` `localhost:8781`.
   Under *Additional application settings → TLS*, turn on **No TLS Verify**, because Ghost's certificate is its own.
4. **Service token:** go to Zero Trust → **Access → Service credentials → Service Tokens → Create**, name it `ghost-phone` and set the duration to *Non-expiring*.
   Copy the Client ID and the Client Secret. Cloudflare shows the secret only once.
5. **Access application:** go to Zero Trust → **Access → Applications → Add → Self-hosted** and enter your domain. Add a policy with
   **Action: Service Auth** and **Include: Service Token = ghost-phone**. Add no other policies.
6. **Start the tunnel:** `sudo cp /opt/ghost/src/docker-compose.frigate.yml /opt/ghost/docker-compose.override.yml && cd /opt/ghost && docker compose up -d cloudflared`
7. **Admin page → Away from home:** enter the address (`https://<your domain>`), the phone's name as shown on the Devices page,
   and the token's Client ID and Client Secret. Save.
8. **Phone:** open the Ghost app at home once. It fetches the away settings. Then switch Wi-Fi off and it should stay connected over mobile data.

## Notes

- Live camera views go through Ghost's signed `/cam/` links. Video that uses WebRTC may fall back to snapshots away from home.
- To stop away access straight away, clear the phone's name on the admin card or delete the service token in Cloudflare.
