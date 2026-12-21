// LovyanGFX panel + LVGL 9 glue + backlight from the LDR.
#pragma once
#include "config.h"
#define LGFX_USE_V1
#include <LovyanGFX.hpp>
#include <lvgl.h>

class LGFX : public lgfx::LGFX_Device {
#if PANEL_ILI9341
  lgfx::Panel_ILI9341 _panel;
#else
  lgfx::Panel_ST7789 _panel;
#endif
  lgfx::Bus_SPI _bus;
  lgfx::Light_PWM _light;

 public:
  LGFX();
};

extern LGFX tft;

void displayBegin();                 // panel, backlight, LVGL display + input device
void backlightTick(bool userActive); // call from loop(): LDR target, dim, sleep
bool screenAsleep();
void wakeScreen();                   // after a touch or a refresh-worthy event
int  ldrRaw();                       // last smoothed LDR reading (shown in Settings)
uint8_t backlightLevel();
