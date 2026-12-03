# Room screen updates over the air (0.4.0+)

**How a screen updates.** GitHub builds and signs each firmware. When a firmware change is
merged, the build is published as a release `screen-v<version>`. Ghost Server checks for new
releases every few hours, downloads one and checks it (size, checksums, ESP32-S3 image, version),
then waits. Nothing goes to a screen until you approve it on the admin page
(System & security → Room screen updates) or turn on automatic updates. Each screen checks in with
Ghost Server every 45 s. When an approved, newer version is waiting, the screen waits for a quiet
moment, downloads it into its spare slot, checks its checksum and signature, and restarts into it.

**Fallback.** A freshly updated version runs on trial. It keeps itself once it reaches Ghost
Server (within 3 minutes). If it can't, or crashes first, the bootloader goes back to the previous
version by itself. A failed update is retried after 30 minutes.

**Signing.** Screens accept an update only if it is signed with the same key as the version
they're running (Espressif's signed-app check in `esp_ota_end`). GitHub holds the key as the
secret `GHOST_FW_SIGNING_KEY`; `tools_build/make_firmware_key.sh` makes it once on the AI PC. So
even someone in control of Ghost Server can't put their own firmware on the screens.

**Layout.** `partitions.csv` has two equal 7.9 MB Ghost slots. nvs (Wi-Fi, pairing, settings),
otadata and phy_init stay where the original Waveshare layout had them. Moving a screen from
the original layout is one last USB install (`update_screen.cmd`, which uses
`install_waveshare_ota.py`). It replaces the original Waveshare firmware on the screen, and the
screen's full backup restores it if ever needed. After that, USB is only for recovery.
