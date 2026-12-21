#include "config.h"
#include "display.h"
#include "touch.h"

LGFX tft;

LGFX::LGFX() {
  {
    auto cfg = _bus.config();
    cfg.spi_host = SPI2_HOST;            // HSPI
    cfg.spi_mode = 0;
    cfg.freq_write = 40000000;
    cfg.freq_read = 16000000;
    cfg.spi_3wire = false;
    cfg.use_lock = true;
    cfg.dma_channel = SPI_DMA_CH_AUTO;
    cfg.pin_sclk = PIN_TFT_SCLK;
    cfg.pin_mosi = PIN_TFT_MOSI;
    cfg.pin_miso = PIN_TFT_MISO;
    cfg.pin_dc = PIN_TFT_DC;
    _bus.config(cfg);
    _panel.setBus(&_bus);
  }
  {
    auto cfg = _panel.config();
    cfg.pin_cs = PIN_TFT_CS;
    cfg.pin_rst = -1;
    cfg.pin_busy = -1;
#if PANEL_VARIANT == 1
    // TPM408-2.8: the glass is 320x240; rotation 2 (MADCTL MY|BGR) with 320 columns
    // matches the Adafruit "rotation 2 + swapped size" set-up proven on this board type.
    cfg.memory_width = 320;
    cfg.memory_height = 240;
    cfg.panel_width = 320;
    cfg.panel_height = 240;
#else
    cfg.memory_width = 240;
    cfg.memory_height = 320;
    cfg.panel_width = 240;
    cfg.panel_height = 320;
#endif
    cfg.offset_x = 0;
    cfg.offset_y = 0;
    cfg.offset_rotation = 0;
    cfg.readable = false;
    cfg.invert = PANEL_INVERT;
    cfg.rgb_order = false;
    cfg.dlen_16bit = false;
    cfg.bus_shared = false;
    _panel.config(cfg);
  }
  {
    auto cfg = _light.config();
    cfg.pin_bl = PIN_TFT_BL;
    cfg.invert = false;
    cfg.freq = 12000;
    cfg.pwm_channel = 7;
    _light.config(cfg);
    _panel.setLight(&_light);
  }
  setPanel(&_panel);
}

// ── LVGL glue ───────────────────────────────────────────────────────────────

static const uint32_t BUF_LINES = 24;
static uint16_t* buf1;
static uint16_t* buf2;

static void flushCb(lv_display_t* disp, const lv_area_t* area, uint8_t* px) {
  uint32_t w = lv_area_get_width(area), h = lv_area_get_height(area);
  tft.startWrite();
  tft.setAddrWindow(area->x1, area->y1, w, h);
  tft.writePixels((uint16_t*)px, w * h, true);   // LVGL RGB565 is little-endian
  tft.endWrite();
  lv_display_flush_ready(disp);
}

static bool swallowUntilRelease = false;

static void touchCb(lv_indev_t*, lv_indev_data_t* data) {
  int16_t x, y;
  bool down = touchRead(x, y);
  if (down && screenAsleep()) {          // the first touch only wakes the screen
    wakeScreen();
    swallowUntilRelease = true;
  }
  if (!down) swallowUntilRelease = false;
  if (down && !swallowUntilRelease) {
    data->point.x = x;
    data->point.y = y;
    data->state = LV_INDEV_STATE_PRESSED;
  } else {
    data->state = LV_INDEV_STATE_RELEASED;
  }
}

static uint32_t tickCb() { return millis(); }

void displayBegin() {
  tft.init();
#if PANEL_VARIANT == 1
  // LovyanGFX rotation 4 = MADCTL MY (+ML): the same one-axis flip as Adafruit's
  // rotation 2. LovyanGFX's own rotation 2 flips both axes (mirrored text).
  tft.setRotation(4);
#else
  tft.setRotation(1);
#endif
  tft.setBrightness(BL_MAX);
  tft.fillScreen(TFT_BLACK);

  lv_init();
  lv_tick_set_cb(tickCb);
  lv_display_t* disp = lv_display_create(SCREEN_W, SCREEN_H);
  size_t bytes = SCREEN_W * BUF_LINES * sizeof(uint16_t);
  buf1 = (uint16_t*)heap_caps_malloc(bytes, MALLOC_CAP_DMA);
  buf2 = (uint16_t*)heap_caps_malloc(bytes, MALLOC_CAP_DMA);
  lv_display_set_buffers(disp, buf1, buf2, bytes, LV_DISPLAY_RENDER_MODE_PARTIAL);
  lv_display_set_flush_cb(disp, flushCb);

  lv_indev_t* indev = lv_indev_create();
  lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
  lv_indev_set_read_cb(indev, touchCb);
}

// ── Backlight ───────────────────────────────────────────────────────────────

static bool asleep = false;
static float ldrSmooth = -1;
static uint8_t level = BL_MAX;
static uint32_t lastLdr = 0;

int ldrRaw() { return (int)ldrSmooth; }
uint8_t backlightLevel() { return level; }
bool screenAsleep() { return asleep; }

void wakeScreen() {
  asleep = false;
  lv_display_trigger_activity(NULL);
}

static uint8_t ldrTarget() {
  if (ldrSmooth < 0) return BL_MAX;
  // Higher reading = darker on the CYD's LDR divider (tune the two RAW values in config.h).
  float t = (ldrSmooth - LDR_BRIGHT_RAW) / float(LDR_DARK_RAW - LDR_BRIGHT_RAW);
  t = t < 0 ? 0 : (t > 1 ? 1 : t);
  return (uint8_t)(BL_MAX - t * (BL_MAX - BL_MIN));
}

void backlightTick(bool) {
  uint32_t now = millis();
  if (now - lastLdr > 500) {
    lastLdr = now;
    int raw = analogRead(PIN_LDR);
    ldrSmooth = ldrSmooth < 0 ? raw : ldrSmooth * 0.9f + raw * 0.1f;
  }
  uint32_t idle = lv_display_get_inactive_time(NULL);
  if (!asleep && idle > SLEEP_AFTER_MS) asleep = true;
  uint8_t want = asleep ? 0 : (idle > DIM_AFTER_MS ? BL_DIM : ldrTarget());
  if (want != level) {
    level = want;
    tft.setBrightness(level);
  }
}
