// Mushroom-Tracker grow-room kiosk (B-032) for the ESP32-2432S028R "CYD".
// Thin client: it shows what /api/kiosk/* returns and sends events. See README.md.
#include <Arduino.h>
#include <lvgl.h>
#include "config.h"
#include "display.h"
#include "evqueue.h"
#include "net.h"
#include "ota.h"
#include "sound.h"
#include "touch.h"
#include "ui.h"

void setup() {
  Serial.begin(115200);
  otaBootCheck();                       // first: a new image that crash-loops is rolled back
  for (int pin : {PIN_LED_R, PIN_LED_G, PIN_LED_B}) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, HIGH);            // RGB LED is active LOW: keep it off
  }
  soundBegin();
  displayBegin();
  touchBegin();
  // Network first: ArduinoOTA and the pull OTA (network task) then work even if the
  // touch calibration below never completes.
  queueBegin();
  netBegin();
  Serial.printf("kiosk %s, host %s\n", FW_VERSION, netHostname().c_str());

  // Calibrate on first boot, or when the screen is held during start-up.
  tft.fillScreen(TFT_BLACK);
  tft.setTextColor(TFT_WHITE);
  tft.setTextDatum(middle_center);
  tft.setFont(&fonts::FreeSans9pt7b);
  tft.drawString("Mushroom kiosk " FW_VERSION, SCREEN_W / 2, SCREEN_H / 2 - 12);
  tft.drawString("Hold the screen to recalibrate", SCREEN_W / 2, SCREEN_H / 2 + 14);
  uint32_t held = 0;
  for (uint32_t t0 = millis(); millis() - t0 < 1500;) {
    if (touchRawPressed()) { if (!held) held = millis(); }
    else held = 0;
    if (held && millis() - held > 1000) break;
    delay(20);
  }
  if (!touchCalibrated() || (held && millis() - held > 1000)) touchCalibrate();

  uiBegin();
}

void loop() {
  lv_timer_handler();
  uiTick();
  backlightTick(false);
  soundTick();
  otaHealthTick();
  delay(5);
}
