// Copy this file to secrets.h (git-ignored) and fill it in. Never commit secrets.h.
#pragma once

#define WIFI_SSID     "your-wifi-name"
#define WIFI_PASSWORD "your-wifi-password"

// The tracker PC. A name ending in .local is looked up with mDNS (Windows answers for
// <computer-name>.local), so no IP is hard-coded. An IP with a DHCP reservation also works.
#define KIOSK_SERVER  "http://your-pc-name.local:5000"

// This kiosk's token: the same value as "kiosk-1=<token>" in the PC's
// MUSHROOM_DEVICE_TOKENS environment variable. At least 16 characters.
#define KIOSK_TOKEN   "paste-the-kiosk-1-token-here"

// ArduinoOTA password (house rule: every board keeps ArduinoOTA as a way back in).
#define OTA_PASSWORD  "change-me"

// House hub (HubClient check-in); only used when built with -D USE_HUBCLIENT.
#define HUB_URL       "http://192.168.0.112"
