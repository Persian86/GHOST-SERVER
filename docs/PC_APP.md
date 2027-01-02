# Ghost PC app: see and manage the AI PC from your phone

The app shows the PC's processor, memory, graphics cards, temperatures, drives, network and containers, at home and away.
It can start, stop and restart containers, show their logs, back up, update Ghost, and restart or shut down the PC.

- **`tools_build/pc_helper.py`** runs on the PC itself as a small service, because Ghost Server can't see or restart anything from inside Docker.
  It opens no network port: Ghost Server talks to it over a socket file in the data folder. It only does a fixed list of things.
- **`ghost_server/pc.py`** passes requests on, only for phones ticked on the admin page, and writes what they did in the security log.
- **Away from home** it uses the same Cloudflare Tunnel as the Ghost phone app (docs/AWAY.md).

## Set up (once)

1. Update Ghost, then on the AI PC run: `sudo python3 /opt/ghost/src/tools_build/pc_helper.py install`
2. On the admin page, press **Add a device** to get a pairing code. At home, open the app and enter it. Approve the phone if Ghost asks.
3. On the admin page, under **Manage this PC**, tick the phone, and **Away from home too**.
4. Open the app once more at home. It collects the away settings then.

After an update that changes `pc_helper.py`, run step 1's command again.

## Turning it on over the network

The helper switches Wake-on-LAN on at every start, and the app remembers the PC's network card. Nothing on a PC that's off can hear the
tunnel, so something at home has to send the signal:

- **On home Wi-Fi:** the app's **Turn on the PC** button sends it.
- **Away:** the router, or anything else at home that stays on. A Firewalla does: its app, **Devices → the PC → Status → Wake Up**.

The PC needs its network cable, and in its BIOS *Wake on LAN* (or *Power on by PCI-E*) on and *ErP* off. Try it at home before relying on it.

## App updates

Merging to main in the Ghost-PC repository builds and signs a new app (its README says how to set the key up once). Ghost Server collects it
like the other Ghost apps: on the admin page, under **Tablet, phone & PC app updates**, press **Update to build …**, or leave automatic updates on.
The GitHub token saved there must be allowed to read the Ghost-PC repository. The app looks when it's opened and every half hour while it's open.
The first update needs a tap; after that Android lets the app update itself when you leave it.

## Limits

- The app reaches the PC through Ghost Server and the tunnel. If either is down, it can't connect, so it can restart those two but not stop them.
- After **Shut down**, the PC can only be turned on over its network cable (below) or with its power button.
- If the PC's system drive is encrypted, a restart waits for its password at the PC. The app warns before restarting.

## Remove

`sudo python3 /opt/ghost/src/tools_build/pc_helper.py remove`
