# Grow-room kiosk (ESP32 CYD)

A touchscreen in the grow room for logging to Mushroom-Tracker in one or two taps:
harvests, stage changes, block endings, and "misted / FAE check / looked OK".
It also shows the day's briefing and what needs doing.

The kiosk is a **thin client**. The tracker decides which actions each block
allows (`lifecycle.py`) and sends them with their labels (`/api/kiosk/*`, in
`kiosk_api.py`). A new state or action is a server change, never a reflash.

## Hardware

**ESP32-2432S028R "Cheap Yellow Display"**: ESP32-WROOM, 4 MB flash, no PSRAM,
2.8" 320x240 TFT, XPT2046 resistive touch, microSD slot, LDR, RGB LED and a
speaker connector. No wiring is needed beyond USB power.

| Part | Pins | Notes |
|---|---|---|
| TFT (HSPI) | SCLK 14, MOSI 13, MISO 12, CS 15, DC 2, backlight 21 | ILI9341 |
| Touch XPT2046 | CLK 25, MOSI 32, MISO 39, CS 33, IRQ 36 | bit-banged, so the SD card can use VSPI |
| microSD (VSPI) | SCK 18, MISO 19, MOSI 23, CS 5 | optional, holds the offline queue; FAT32 |
| LDR | 34 | sets the backlight |
| Speaker | 26 | any small 8 ohm speaker on the 2-pin "SPEAK" connector |
| RGB LED | R 4, G 16, B 17 (active LOW) | kept off |

### Panel variants

`include/config.h` picks the panel:

- `PANEL_VARIANT 1` (default): the **USB-C board marked TPM408-2.8**. Its glass is
  natively 320x240, so no standard rotation fits. It uses rotation 2 with a 320x240
  memory size (the same setting proven on another board of this kind).
- `PANEL_VARIANT 0`: the classic micro-USB CYD (240x320 glass, rotation 1).
- `PANEL_ILI9341 0`: the ST7789 boards ("CYD2USB"). If colours look inverted, set
  `PANEL_INVERT 1`.

If the picture is mirrored or shifted, try the other variant first.

### Mounting

Mount it **outside** the tents. The case should leave the LDR (next to the screen)
uncovered. Keep it out of direct mist and away from humidifier outlets. Condensation
on a resistive panel reads as a press: the firmware ignores noisy or light contacts,
and ignores a "press" that sits still for 15 s until it lets go.

## Building

You need PlatformIO (`pip install platformio`, or the VS Code extension). On
Windows, run it from PowerShell or cmd, **not Git Bash**: the ESP32 tool installer
refuses MSYS shells.

```powershell
cd kiosk
copy include\secrets.example.h include\secrets.h   # then fill it in, see below
pio run                                           # build only
```

The first build downloads the ESP32 toolchain, which takes several minutes. The
platform is pioarduino (Arduino-ESP32 core 3.x and later), the same family of core
as the other house boards. `pre_build.py` works around two build issues (see its
header).

Partition scheme: `min_spiffs.csv`, which gives two 1.9 MB app slots for OTA. The
first USB flash sets it, and every OTA update keeps it.

## Secrets

`include/secrets.h` is git-ignored. Never commit it. It holds:

| Setting | What |
|---|---|
| `WIFI_SSID`, `WIFI_PASSWORD` | the house Wi-Fi |
| `KIOSK_SERVER` | the tracker PC, e.g. `http://your-pc-name.local:5000`. A `.local` name is looked up with mDNS, so no IP is hard-coded. |
| `KIOSK_TOKEN` | this kiosk's token (16+ characters) |
| `OTA_PASSWORD` | ArduinoOTA password (house rule: every board keeps ArduinoOTA) |
| `HUB_URL` | house hub, for the HubClient check-in |

**The server side of the token.** Set a Windows *user* environment variable on the
tracker PC, then restart the tracker app:

```
MUSHROOM_DEVICE_TOKENS = kiosk-1=<the same token>
```

Separate several devices with commas (`kiosk-1=...,esp-mt1-top=...`). Only device
names starting with `kiosk` may use the kiosk API. To make a token:
`python -c "import secrets; print(secrets.token_urlsafe(24))"`.

## First flash (USB)

**Flashing a board needs Paul's yes** (team rule).

1. Plug the CYD in. It shows up as a CH340 COM port. CH340 boards can share one COM
   number, so check which board is on the port first.
2. Many CYDs have no working auto-reset. Hold **BOOT**, tap **RST**, then release
   **BOOT**.
3. Run `pio run -t upload --upload-port COMx`.
4. On first boot the screen asks you to touch four crosshairs. That calibration is
   saved on the board.

Later updates go over the network (below), so USB is only needed once.

## Calibration

- First boot: it runs automatically.
- Hold the screen during the start-up message (1 s) to run it again.
- Hidden gesture: **hold the clock (top right) for 3 seconds**.
- Or use **More > Recalibrate touch**.

## Using it

- **Status bar**: Wi-Fi signal, Online/Offline (tracker reachable), time of the last
  sync, **Q n** (events waiting to be sent), and the clock.
- **Home**: the briefing summary and what's due today. Tap an item to open its block.
- **Blocks**: active blocks with their stage and days in that stage. Tap one for its
  actions. Contaminated, Discard and Done ask "Yes?" first. Harvest opens a keypad.
  Move to tent shows the tents.
- **Quick**: tap Misted, FAE check or Looked OK, then tap the block. Two taps.
- **More**: firmware version, network details, the light-sensor reading,
  Sync now, Check update, Recalibrate touch.

After every save the kiosk shows a message with **Undo** for 10 s. It chirps
when the save is confirmed or queued, and buzzes low when the save is refused.

**Offline.** Every tap is written to the queue first: the SD card, or the board's
flash when there's no card (about 25 events). It is sent straight away if the
tracker is reachable, otherwise every 30 s. Events carry a UUID, so a resend is
never saved twice. Each event keeps the time of the tap: a harvest logged offline
on Monday is dated Monday. Undo on a queued event just removes it from the queue.

**Screen.** The brightness follows the room light (LDR). It dims after 60 s
without a touch, and the backlight goes off after 5 minutes. The first touch only
wakes it, and Home and Blocks refresh on wake and every 5 minutes.

Each board's status page is at `http://<board-ip>/`. The board also checks in
with the house hub.

## OTA: publishing an update

The kiosk checks `GET /api/kiosk/firmware` 60 s after boot and then every 6 hours
(or when you tap **More > Check update**). It downloads a newer version only.
It checks the SHA-256 the server gives, writes the inactive slot and reboots.

1. Bump `FW_VERSION` in `include/config.h` (semver, e.g. `0.1.1`), then run
   `pio run`.
2. Copy `.pio/build/cyd/firmware.bin` to the firmware folder on the tracker PC as
   **`kiosk-0.1.1.bin`**. The folder is `%MUSHROOM_OPS_DIR%\lab\firmware\kiosk\`,
   or `MUSHROOM_KIOSK_FIRMWARE_DIR` if that is set. Firmware binaries never go in
   the repo.
3. That's all. A file is offered only after it has sat unchanged for 30 s, so a
   half-copied file is never sent. Copying a binary into that folder is the
   go-ahead for that update.

**Rollback.** A new image is on trial until it has run for 15 s with Wi-Fi up.
If it doesn't reach that within 60 s, or crashes on 3 boots in a row, the kiosk
switches back to the previous image. It remembers the bad version and never
installs it again. The bootloader's own rollback is enabled too. The tracker PC
being down doesn't count against an image. **More** shows the result of the last
update.

ArduinoOTA (`espota`, with `OTA_PASSWORD`) also works, as on the other house
boards.

## Server API (summary)

The tracker repo holds the code and tests (`kiosk_api.py`,
`tests/test_kiosk_api.py`). All endpoints need `Authorization: Bearer <token>`.
Responses are compact ASCII JSON under 8 KB, always with `"v": 1`.

| Endpoint | Use |
|---|---|
| `GET /api/kiosk/home` | briefing summary (600 characters max), due items, active count, quick actions |
| `GET /api/kiosk/batches` | active blocks: id, label, species, state, days in state, location |
| `GET /api/kiosk/batches/<id>` | detail plus the actions allowed now, with labels, confirm flags and inputs |
| `POST /api/kiosk/events` | 1-50 events `{uuid, ts (UTC Z), batch_id, action, params}`; one result each: `ok`, `duplicate`, `rejected`, or `retry` (kept queued) |
| `DELETE /api/kiosk/events/<uuid>` | undo, within 2 minutes on the server, and only if nothing changed the block since |
| `GET /api/kiosk/firmware?current=X.Y.Z` | latest version, `update`, url, sha256, size |

## Known limitations

- Plain HTTP on the LAN with a bearer token. The tracker's web pages have no login
  either; keep port 5000 off the internet.
- A tap made before the clock was set (no Wi-Fi since power-up) is dated from uptime
  once the clock syncs. If the kiosk restarts before then, it gets the send time
  instead.
- The flash fallback holds about 25 events; use an SD card for long outages.
- The backlight's light-sensor range (`LDR_BRIGHT_RAW` / `LDR_DARK_RAW`) is a guess.
  Read the value under **More** in the room's light and dark to tune it.
- The display settings and colours were tested in code only until the first flash.
