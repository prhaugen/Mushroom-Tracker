#include "touch.h"
#include <Preferences.h>
#include "config.h"
#include "display.h"

struct Cal {
  uint8_t swap;          // raw X follows screen Y
  int16_t xr0, xr1;      // raw at screen x = CAL_INSET and x = W-1-CAL_INSET
  int16_t yr0, yr1;      // raw at screen y = CAL_INSET and y = H-1-CAL_INSET
};
static Cal cal;
static bool haveCal = false;

// ── XPT2046 bit-bang ───────────────────────────────────────────────────────

// Clocked at ~250 kHz: the ADC samples during the last 3 command clocks and needs
// >= 1.5 us for it. Full-speed digitalWrite gave short, low, noisy readings.
static inline void clk() {
  delayMicroseconds(2);
  digitalWrite(PIN_TOUCH_CLK, HIGH);
  delayMicroseconds(2);
  digitalWrite(PIN_TOUCH_CLK, LOW);
}

static uint16_t xfer(uint8_t cmd) {
  for (int i = 7; i >= 0; i--) {
    digitalWrite(PIN_TOUCH_MOSI, (cmd >> i) & 1);
    clk();
  }
  // DIN must stay low while the result clocks out: a high DIN here is read as the
  // start bit of a new command and garbles the conversion.
  digitalWrite(PIN_TOUCH_MOSI, LOW);
  uint16_t r = 0;
  for (int i = 0; i < 16; i++) {
    delayMicroseconds(2);
    digitalWrite(PIN_TOUCH_CLK, HIGH);
    delayMicroseconds(1);
    r = (r << 1) | digitalRead(PIN_TOUCH_MISO);
    delayMicroseconds(1);
    digitalWrite(PIN_TOUCH_CLK, LOW);
  }
  return (r >> 3) & 0x0FFF;
}

static int median5(int* v) {
  for (int i = 1; i < 5; i++)
    for (int j = i; j > 0 && v[j - 1] > v[j]; j--) { int t = v[j]; v[j] = v[j - 1]; v[j - 1] = t; }
  return v[2];
}

// One burst: pressure plus 5 X/Y pairs. False when no press, too light, or noisy
// (a droplet or a sliding finger gives scattered samples).
static bool sample(int& rx, int& ry) {
  int irq = digitalRead(PIN_TOUCH_IRQ);   // logged only: pressure decides (works even if PENIRQ doesn't)
  digitalWrite(PIN_TOUCH_CS, LOW);
  int z1 = xfer(0xB3), z2 = xfer(0xC3);
  int z = z1 + 4095 - z2;
  int xs[5], ys[5];
  xfer(0xD3); xfer(0x93);                        // first pair settles the panel: discard
  for (int i = 0; i < 5; i++) { xs[i] = xfer(0xD3); ys[i] = xfer(0x93); }
  xfer(0xD0);                                    // power down, PENIRQ back on
  digitalWrite(PIN_TOUCH_CS, HIGH);
  int mx = median5(xs), my = median5(ys);
  static uint32_t lastLog = 0;
  if (!haveCal && z1 > 0 && millis() - lastLog > 250) {          // raw values on serial while calibrating
    lastLog = millis();
    Serial.printf("touch raw irq=%d z1=%d z2=%d z=%d x=%d..%d y=%d..%d\n", irq, z1, z2, z, xs[0], xs[4], ys[0], ys[4]);
  }
  if (z1 == 0 || z < TOUCH_Z_MIN) return false;
  if (xs[3] - xs[1] > TOUCH_MAX_SPREAD || ys[3] - ys[1] > TOUCH_MAX_SPREAD) return false;
  // Stuck at a rail = no contact. Real corners read as low as ~45 on this panel.
  if (mx < 8 || mx > 4087 || my < 8 || my > 4087) return false;
  rx = mx;
  ry = my;
  return true;
}

bool touchRawPressed() {
  int x, y;
  return sample(x, y);
}

static int16_t mapAxis(int raw, int r0, int r1, int s0, int s1, int maxv) {
  long v = s0 + (long)(raw - r0) * (s1 - s0) / (r1 - r0);
  return (int16_t)(v < 0 ? 0 : (v > maxv ? maxv : v));
}

static void toScreen(int rx, int ry, int16_t& x, int16_t& y) {
  if (cal.swap) { int t = rx; rx = ry; ry = t; }
  x = mapAxis(rx, cal.xr0, cal.xr1, CAL_INSET, SCREEN_W - 1 - CAL_INSET, SCREEN_W - 1);
  y = mapAxis(ry, cal.yr0, cal.yr1, CAL_INSET, SCREEN_H - 1 - CAL_INSET, SCREEN_H - 1);
}

// ── Debounced read ─────────────────────────────────────────────────────────

bool touchRead(int16_t& x, int16_t& y) {
  static int goodReads = 0, emptyReads = 0;
  static bool down = false, stuck = false;
  static uint32_t stillSince = 0;
  static int16_t lx = 0, ly = 0;
  if (!haveCal) return false;

  int rx, ry;
  if (sample(rx, ry)) {
    goodReads++;
    emptyReads = 0;
    int16_t nx, ny;
    toScreen(rx, ry, nx, ny);
    if (!down && goodReads >= TOUCH_PRESS_READS) {
      down = true;
      stillSince = millis();
      lx = nx;
      ly = ny;
    } else if (down) {
      if (abs(nx - lx) > 6 || abs(ny - ly) > 6) stillSince = millis();
      lx = (lx * 1 + nx * 3) / 4;                // light smoothing
      ly = (ly * 1 + ny * 3) / 4;
      // Condensation can hold the panel "pressed" in one spot: ignore it until it lets go.
      if (millis() - stillSince > TOUCH_STUCK_MS) stuck = true;
    }
  } else {
    emptyReads++;
    goodReads = 0;
    if (down && emptyReads >= TOUCH_RELEASE_READS) {
      down = false;
      stuck = false;
    }
  }
  x = lx;
  y = ly;
  return down && !stuck;
}

// ── Calibration ────────────────────────────────────────────────────────────

static void loadCal() {
  Preferences p;
  p.begin("kiosk", true);
  haveCal = p.getBytesLength("touchcal2") == sizeof(Cal) &&
            p.getBytes("touchcal2", &cal, sizeof(Cal)) == sizeof(Cal);
  p.end();
}

bool touchCalibrated() { return haveCal; }

void touchBegin() {
  pinMode(PIN_TOUCH_CLK, OUTPUT);
  pinMode(PIN_TOUCH_MOSI, OUTPUT);
  pinMode(PIN_TOUCH_CS, OUTPUT);
  pinMode(PIN_TOUCH_MISO, INPUT);
  pinMode(PIN_TOUCH_IRQ, INPUT);
  digitalWrite(PIN_TOUCH_CS, HIGH);
  digitalWrite(PIN_TOUCH_CLK, LOW);
  loadCal();
}

// Average a steady press: 300 ms of good samples, then wait for release.
static void capture(int sx, int sy, int& rx, int& ry) {
  for (;;) {
    tft.fillScreen(TFT_BLACK);
    tft.setTextColor(TFT_WHITE);
    tft.setTextDatum(middle_center);
    tft.setFont(&fonts::FreeSans9pt7b);
    tft.drawString("Touch the cross firmly", SCREEN_W / 2, SCREEN_H / 2 - 10);
    tft.drawString("(calibrating the screen)", SCREEN_W / 2, SCREEN_H / 2 + 14);
    tft.drawLine(sx - 12, sy, sx + 12, sy, TFT_YELLOW);
    tft.drawLine(sx, sy - 12, sx, sy + 12, TFT_YELLOW);
    tft.drawCircle(sx, sy, 6, TFT_YELLOW);
    while (touchRawPressed()) delay(20);        // previous finger off
    delay(200);
    long ax = 0, ay = 0;
    int n = 0;
    uint32_t start = 0;
    for (;;) {
      int x, y;
      if (sample(x, y)) {
        if (!n) start = millis();
        ax += x; ay += y; n++;
        if (millis() - start > 300 && n >= 8) break;
      } else if (n) {
        n = 0; ax = ay = 0;                         // let go too early: start over
      }
      delay(10);
    }
    rx = ax / n;
    ry = ay / n;
    tft.fillCircle(sx, sy, 8, TFT_GREEN);
    while (touchRawPressed()) delay(20);
    delay(150);
    return;
  }
}

void touchCalibrate() {
  const int L = CAL_INSET, R = SCREEN_W - 1 - CAL_INSET, T = CAL_INSET, B = SCREEN_H - 1 - CAL_INSET;
  for (;;) {
    int x[4], y[4];
    capture(L, T, x[0], y[0]);
    capture(R, T, x[1], y[1]);
    capture(L, B, x[2], y[2]);
    capture(R, B, x[3], y[3]);
    Cal c;
    // Moving right along the top row: whichever raw axis changed more is screen X.
    c.swap = abs(y[1] - y[0]) > abs(x[1] - x[0]);
    if (c.swap)
      for (int i = 0; i < 4; i++) { int t = x[i]; x[i] = y[i]; y[i] = t; }
    c.xr0 = (x[0] + x[2]) / 2;
    c.xr1 = (x[1] + x[3]) / 2;
    c.yr0 = (y[0] + y[1]) / 2;
    c.yr1 = (y[2] + y[3]) / 2;
    if (abs(c.xr1 - c.xr0) > 1000 && abs(c.yr1 - c.yr0) > 800) {
      cal = c;
      haveCal = true;
      Preferences p;
      p.begin("kiosk", false);
      p.putBytes("touchcal2", &cal, sizeof(Cal));
      p.end();
      tft.fillScreen(TFT_BLACK);
      return;
    }
    tft.fillScreen(TFT_RED);
    tft.setTextColor(TFT_WHITE);
    tft.drawString("Didn't line up - once more", SCREEN_W / 2, SCREEN_H / 2);
    delay(1500);
  }
}
