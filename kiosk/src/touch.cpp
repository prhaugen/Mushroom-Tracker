#include "touch.h"
#include <Preferences.h>
#include "config.h"
#include "display.h"

// 3x3 grid calibration. This panel is not linear across its width (the centre
// reads well toward one edge), so each axis gets two segments: edge-centre-edge.
struct Cal {
  uint8_t swap;          // raw X follows screen Y
  int16_t xr[3];         // raw at screen x = CAL_INSET, W/2, W-1-CAL_INSET (column averages)
  int16_t yr[3];         // raw at screen y = CAL_INSET, H/2, H-1-CAL_INSET (row averages)
};
static const int CAL_SX[3] = {CAL_INSET, SCREEN_W / 2, SCREEN_W - 1 - CAL_INSET};
static const int CAL_SY[3] = {CAL_INSET, SCREEN_H / 2, SCREEN_H - 1 - CAL_INSET};
static Cal cal;
static bool haveCal = false;
static int lastZ = 0;                       // pressure of the last good sample
static int dbgRx, dbgRy, dbgX = -1, dbgY = -1, dbgZ;   // last press, for the status page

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
  int z1 = xfer(0xB1), z2 = xfer(0xC1);   // PD=01: ADC stays on, internal reference off
  int z = z1 + 4095 - z2;
  int xs[5], ys[5];
  // One axis at a time: every switch re-drives the panel, and the first reading
  // after a switch hasn't settled, so it is thrown away.
  xfer(0xD1);
  for (int i = 0; i < 5; i++) xs[i] = xfer(0xD1);
  xfer(0x91);
  for (int i = 0; i < 5; i++) ys[i] = xfer(0x91);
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
  lastZ = z;
  return true;
}

bool touchRawPressed() {
  int x, y;
  return sample(x, y);
}

// Two-segment map: the segment is picked by which side of the middle reading the
// raw value falls on; beyond the outer points the outer segment carries on.
static int16_t mapAxis(int raw, const int16_t* r, const int* sc, int maxv) {
  bool firstHalf = (long)(raw - r[1]) * (r[0] - r[1]) > 0;
  int i = firstHalf ? 0 : 1;
  long v = sc[i] + (long)(raw - r[i]) * (sc[i + 1] - sc[i]) / (r[i + 1] - r[i]);
  return (int16_t)(v < 0 ? 0 : (v > maxv ? maxv : v));
}

static void toScreen(int rx, int ry, int16_t& x, int16_t& y) {
  if (cal.swap) { int t = rx; rx = ry; ry = t; }
  x = mapAxis(rx, cal.xr, CAL_SX, SCREEN_W - 1);
  y = mapAxis(ry, cal.yr, CAL_SY, SCREEN_H - 1);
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
      dbgRx = rx; dbgRy = ry; dbgX = nx; dbgY = ny; dbgZ = lastZ;
      Serial.printf("touch at %d,%d (raw %d,%d z=%d)\n", nx, ny, rx, ry, lastZ);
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
  haveCal = p.getBytesLength("touchcal4") == sizeof(Cal) &&
            p.getBytes("touchcal4", &cal, sizeof(Cal)) == sizeof(Cal);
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

static int medianOf(int* v, int n) {
  for (int i = 1; i < n; i++)
    for (int j = i; j > 0 && v[j - 1] > v[j]; j--) { int t = v[j]; v[j] = v[j - 1]; v[j - 1] = t; }
  return v[n / 2];
}

static void drawTarget(int sx, int sy, const char* line1, const char* line2) {
  tft.fillScreen(TFT_BLACK);
  tft.setTextColor(TFT_WHITE);
  tft.setTextDatum(middle_center);
  tft.setFont(&fonts::FreeSans9pt7b);
  int ty = sy < SCREEN_H / 2 ? SCREEN_H / 2 + 30 : SCREEN_H / 2 - 30;   // keep text off the target
  tft.drawString(line1, SCREEN_W / 2, ty - 12);
  tft.drawString(line2, SCREEN_W / 2, ty + 12);
  tft.drawLine(sx - 12, sy, sx + 12, sy, TFT_YELLOW);
  tft.drawLine(sx, sy - 12, sx, sy + 12, TFT_YELLOW);
  tft.drawCircle(sx, sy, 6, TFT_YELLOW);
}

// A steady press: skip the first 150 ms (the finger is still rolling on), then
// take the median of the next 300 ms. Waits for release afterwards.
static void capture(int sx, int sy, int& rx, int& ry, const char* line1, const char* line2) {
  drawTarget(sx, sy, line1, line2);
  while (touchRawPressed()) delay(20);          // previous finger off
  delay(200);
  static int bx[64], by[64];
  for (;;) {
    int n = 0;
    uint32_t start = 0;
    bool lifted = false;
    for (;;) {
      int x, y;
      if (sample(x, y) && lastZ >= 2 * TOUCH_Z_MIN) {
        if (!start) start = millis();
        uint32_t held = millis() - start;
        if (held >= 150 && n < 64) { bx[n] = x; by[n] = y; n++; }
        if (held >= 450 && n >= 8) break;
      } else if (start) { lifted = true; break; }  // let go too early: start over
      delay(8);
    }
    if (lifted) continue;
    rx = medianOf(bx, n);
    ry = medianOf(by, n);
    Serial.printf("cal point %d,%d -> raw %d,%d (%d samples)\n", sx, sy, rx, ry, n);
    break;
  }
  tft.fillCircle(sx, sy, 8, TFT_GREEN);
  while (touchRawPressed()) delay(20);
  delay(150);
}

static bool monotonic(const int16_t* r, int minSpan) {
  return abs(r[2] - r[0]) >= minSpan && (long)(r[1] - r[0]) * (r[2] - r[1]) > 0;
}

void touchCalibrate() {
  const char* a = "Press the cross firmly";
  const char* b = "until it turns green";
  for (int round = 1;; round++) {
    int x[3][3], y[3][3];                        // [row][col], raw
    for (int r = 0; r < 3; r++)
      for (int c = 0; c < 3; c++) {
        char l2[32];
        snprintf(l2, sizeof l2, "until it turns green (%d of 9)", r * 3 + c + 1);
        capture(CAL_SX[c], CAL_SY[r], x[r][c], y[r][c], a, l2);
      }
    Cal cc;
    // Moving right along the top row: whichever raw axis changed more is screen X.
    cc.swap = abs(y[0][2] - y[0][0]) > abs(x[0][2] - x[0][0]);
    if (cc.swap)
      for (int r = 0; r < 3; r++)
        for (int c = 0; c < 3; c++) { int t = x[r][c]; x[r][c] = y[r][c]; y[r][c] = t; }
    for (int i = 0; i < 3; i++) {
      cc.xr[i] = (x[0][i] + x[1][i] + x[2][i]) / 3;   // column i
      cc.yr[i] = (y[i][0] + y[i][1] + y[i][2]) / 3;   // row i
    }
    Serial.printf("cal swap=%d x %d,%d,%d y %d,%d,%d\n", cc.swap, cc.xr[0], cc.xr[1], cc.xr[2],
                  cc.yr[0], cc.yr[1], cc.yr[2]);
    const char* why = nullptr;
    char msg[40];
    if (!monotonic(cc.xr, 800) || !monotonic(cc.yr, 600)) {
      why = "Didn't line up - once more";
    } else {
      // Check off the grid, down where the tab buttons are.
      Cal keep = cal;
      cal = cc;
      const int tx = SCREEN_W / 4, ty = SCREEN_H * 3 / 4;
      int rx, ry;
      capture(tx, ty, rx, ry, "Last one: press the cross", "to check");
      int16_t px, py;
      toScreen(rx, ry, px, py);
      int err = (int)sqrtf((px - tx) * (px - tx) + (py - ty) * (py - ty));
      Serial.printf("cal check: %d,%d landed at %d,%d (off by %d px)\n", tx, ty, px, py, err);
      tft.fillCircle(px, py, 5, TFT_RED);
      delay(600);
      if (err > TOUCH_CHECK_PX && round < 3) {        // third time: keep it rather than loop forever
        cal = keep;
        snprintf(msg, sizeof msg, "Off by %d px - once more", err);
        why = msg;
      }
    }
    if (!why) {
      cal = cc;
      haveCal = true;
      Preferences p;
      p.begin("kiosk", false);
      p.putBytes("touchcal4", &cal, sizeof(Cal));
      p.end();
      tft.fillScreen(TFT_BLACK);
      return;
    }
    tft.fillScreen(TFT_RED);
    tft.setTextColor(TFT_WHITE);
    tft.setTextDatum(middle_center);
    tft.drawString(why, SCREEN_W / 2, SCREEN_H / 2);
    delay(1800);
  }
}

String touchDebug() {
  char b[160];
  if (!haveCal) return "not calibrated";
  int n = snprintf(b, sizeof b, "cal swap=%d x %d,%d,%d y %d,%d,%d", cal.swap, cal.xr[0], cal.xr[1], cal.xr[2],
                   cal.yr[0], cal.yr[1], cal.yr[2]);
  if (dbgX >= 0)
    snprintf(b + n, sizeof b - n, "\nlast press %d,%d (raw %d,%d z=%d)", dbgX, dbgY, dbgRx, dbgRy, dbgZ);
  return b;
}
