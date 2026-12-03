#pragma once
#include <stdbool.h>

// Over-the-air updates from Ghost Server (A/B slots with automatic fallback).
//
// A new version boots "on trial". It keeps itself only after it reaches Ghost Server
// (ghost_ota_confirm); if it can't within 3 minutes, or crashes before then, the screen goes
// back to the version it had. Updates are only accepted when Espressif's signed-app check in
// esp_ota_end passes, i.e. the image was signed by the Ghost build on GitHub.

void ghost_ota_init(void);
void ghost_ota_confirm(void);
const char *ghost_ota_version(void);
// "" when nothing is happening, otherwise a short line for the screen ("Updating Ghost 40%").
const char *ghost_ota_status(void);
// Ghost Server offers a version. Starts a download if it's newer than this one and no update is
// already running. url is the full https:// address; auth the Authorization header value; pem
// the pinned server certificate (NULL for plain http). idle() says whether the screen is free.
void ghost_ota_offer(const char *version, const char *sha256_hex, int size, const char *url,
                     const char *auth, const char *pem, bool (*idle)(void));
