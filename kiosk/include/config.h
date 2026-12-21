// Kiosk build settings: pins, panel variant and timings. Secrets live in secrets.h.
#pragma once

#ifndef FW_VERSION
#define FW_VERSION "0.1.5"          // bump for every OTA release (semver, X.Y.Z)
#endif

// ── Panel ──────────────────────────────────────────────────────────────────
// Driver: 1 = ILI9341 (both CYDs seen so far), 0 = ST7789 (some "CYD2USB" boards).
#ifndef PANEL_ILI9341
#define PANEL_ILI9341 1
#endif
// Variant: 1 = TPM408-2.8 USB-C board (glass is natively 320x240),
//          0 = classic micro-USB CYD (240x320 portrait glass, rotation 1 for landscape).
#ifndef PANEL_VARIANT
#define PANEL_VARIANT 1
#endif
#ifndef PANEL_INVERT
#define PANEL_INVERT 0              // set 1 if colours come out inverted
#endif

#define SCREEN_W 320
#define SCREEN_H 240

// Display (HSPI)
#define PIN_TFT_SCLK 14
#define PIN_TFT_MOSI 13
#define PIN_TFT_MISO 12
#define PIN_TFT_CS   15
#define PIN_TFT_DC    2
#define PIN_TFT_BL   21

// Touch XPT2046 (own pins, bit-banged so the SD card can have VSPI)
#define PIN_TOUCH_CLK  25
#define PIN_TOUCH_MOSI 32
#define PIN_TOUCH_MISO 39
#define PIN_TOUCH_CS   33
#define PIN_TOUCH_IRQ  36

// SD card (VSPI)
#define PIN_SD_SCK  18
#define PIN_SD_MISO 19
#define PIN_SD_MOSI 23
#define PIN_SD_CS    5

// RGB LED (active LOW), LDR, speaker
#define PIN_LED_R 4
#define PIN_LED_G 16
#define PIN_LED_B 17
#define PIN_LDR   34
#define PIN_SPEAKER 26

// ── Touch filtering (resistive panel, damp or gloved fingers) ──────────────
#define TOUCH_Z_MIN        350      // pressure below this is not a touch
#define TOUCH_MAX_SPREAD   100      // raw spread allowed across one burst of samples
#define TOUCH_PRESS_READS    2      // consecutive good reads before a press counts
#define TOUCH_RELEASE_READS  2      // consecutive empty reads before a release counts
#define TOUCH_STUCK_MS   15000      // a press that never moves for this long is ignored (condensation)
#define CAL_INSET           20      // crosshair distance from the corners
#define TOUCH_CHECK_PX      15      // centre check after calibrating: max error

// ── Backlight ──────────────────────────────────────────────────────────────
#define BL_MIN        30            // brightness in a dark room (0-255)
#define BL_MAX       255            // brightness in bright light
#define BL_DIM        12            // after DIM_AFTER_MS idle
#define LDR_BRIGHT_RAW  40          // LDR reading in bright light (see Settings to tune)
#define LDR_DARK_RAW  1500          // LDR reading in the dark

// ── Timings (ms) ───────────────────────────────────────────────────────────
#define DIM_AFTER_MS       60000UL
#define SLEEP_AFTER_MS    300000UL
#define REFRESH_MS        300000UL  // Home and Blocks refresh
#define REPLAY_MS          30000UL  // retry the offline queue
#define OTA_FIRST_MS       60000UL  // first update check after boot
#define OTA_EVERY_MS    21600000UL  // then every 6 h
#define OTA_RETRY_MS      300000UL  // after a failed check
#define HEALTHY_AFTER_MS   15000UL  // a new image is marked good after this, with Wi-Fi up...
#define HEALTHY_WITHIN_MS  60000UL  // ...or rolled back if it can't by this time
#define UNDO_MS            10000UL
#define TOAST_MS            4000UL

#define TZ_CHICAGO "CST6CDT,M3.2.0,M11.1.0"
#define NTP_SERVER "pool.ntp.org"

#define QUEUE_MAX_EVENTS  200       // SD; the NVS fallback holds fewer (by size)
#define FLUSH_BATCH        20
