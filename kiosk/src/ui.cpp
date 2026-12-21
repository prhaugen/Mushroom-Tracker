#include "ui.h"
#include <ArduinoJson.h>
#include <lvgl.h>
#include "config.h"
#include "display.h"
#include "evqueue.h"
#include "net.h"
#include "ota.h"
#include "sound.h"
#include "touch.h"

// ── Layout ─────────────────────────────────────────────────────────────────
static const int BAR_H = 24, TAB_H = 48;
static const int CONTENT_H = SCREEN_H - BAR_H - TAB_H;   // 168

static const uint32_t C_BG = 0x101418, C_PANEL = 0x1d252c, C_BTN = 0x2f3d4a, C_OK = 0x1e8449,
                      C_WARN = 0xb9770e, C_DANGER = 0xa93226, C_INFO = 0x2e4053, C_MUTED = 0x8a9aa6;

#define F14 (&lv_font_montserrat_14)
#define F20 (&lv_font_montserrat_20)
#define F28 (&lv_font_montserrat_28)

// ── Data from the server (fixed sizes: payloads are capped server-side) ─────
struct BatchRow { int id; char label[17]; char species[25]; char state[16]; int days; char loc[13]; };
struct DueRow { int batchId; char label[17]; char text[61]; char sev[9]; };
struct Care { char id[16]; char label[16]; };
struct Action {
  char id[24]; char label[24]; bool confirm; bool danger;
  char input[8];                  // "", "grams", "choice"
  int min, max; char field[16];
  int nOpt; int optVal[8]; char optLabel[8][17];
};
struct Detail {
  bool loaded; int id; char label[17]; char species[25]; char state[16]; int days; char loc[13];
  int flushes; int yieldG; char note[81]; int nAct; Action act[8]; int nCare; Care care[4];
};

static BatchRow batches[40];
static int nBatches = -1;                    // -1 = never loaded
static DueRow due[8];
static int nDue = 0;
static char summary[601] = "";
static char briefDate[11] = "";
static int activeCount = 0;
static bool homeLoaded = false;
static Care care[4];
static int nCare = 0;
static Detail blk{};

// ── UI state ───────────────────────────────────────────────────────────────
enum Screen { SCR_HOME, SCR_BATCHES, SCR_DETAIL, SCR_QUICK, SCR_PICK, SCR_MORE };
static Screen screen = SCR_HOME;
static int detailId = 0;
static int quickCare = -1;

static lv_obj_t *bar, *lblWifi, *lblSrv, *lblSync, *lblQueue, *lblClock, *content, *tabs[4];
static lv_obj_t *overlay = nullptr, *toastObj = nullptr, *toastLbl = nullptr, *toastUndo = nullptr;

static char lastUuid[37] = "";
static int lastBatch = 0;
static bool awaitingResult = false;
static uint32_t undoUntil = 0, toastUntil = 0;
static uint32_t lastRefresh = 0, lastHomeTry = 0, lastBarDraw = 0;
static bool wasAsleep = false, calRequested = false;

static void showScreen(Screen s);
static void render();

// ── Small builders ─────────────────────────────────────────────────────────

static lv_obj_t* label(lv_obj_t* parent, const char* text, const lv_font_t* font = F14,
                       uint32_t color = 0xffffff, int width = 0) {
  lv_obj_t* l = lv_label_create(parent);
  lv_label_set_text(l, text);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(color), 0);
  if (width) {
    lv_obj_set_width(l, width);
    lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);
  }
  return l;
}

static lv_obj_t* button(lv_obj_t* parent, const char* text, lv_event_cb_t cb, void* ud, int w, int h,
                        uint32_t color = C_BTN, const lv_font_t* font = F20, bool left = false) {
  lv_obj_t* b = lv_button_create(parent);
  lv_obj_set_size(b, w, h);
  lv_obj_set_style_bg_color(b, lv_color_hex(color), 0);
  lv_obj_set_style_radius(b, 8, 0);
  lv_obj_set_style_pad_all(b, 4, 0);
  lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, ud);
  lv_obj_t* l = label(b, text, font, 0xffffff, w - 12);
  lv_obj_set_style_text_align(l, left ? LV_TEXT_ALIGN_LEFT : LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_center(l);
  return b;
}

static lv_obj_t* column(lv_obj_t* parent) {
  lv_obj_t* c = lv_obj_create(parent);
  lv_obj_set_size(c, lv_pct(100), LV_SIZE_CONTENT);
  lv_obj_set_style_bg_opa(c, LV_OPA_TRANSP, 0);
  lv_obj_set_style_border_width(c, 0, 0);
  lv_obj_set_style_pad_all(c, 0, 0);
  lv_obj_set_style_pad_row(c, 6, 0);
  lv_obj_set_style_pad_column(c, 6, 0);
  lv_obj_set_flex_flow(c, LV_FLEX_FLOW_ROW_WRAP);
  lv_obj_remove_flag(c, LV_OBJ_FLAG_SCROLLABLE);
  return c;
}

#define UD(i) ((void*)(intptr_t)(i))
#define UDI(e) ((int)(intptr_t)lv_event_get_user_data(e))

// ── Toast with Undo ────────────────────────────────────────────────────────

enum ToastKind { T_INFO, T_OK, T_ERR };

static void toast(const char* text, ToastKind kind, bool withUndo) {
  uint32_t color = kind == T_OK ? C_OK : (kind == T_ERR ? C_DANGER : C_INFO);
  lv_obj_set_style_bg_color(toastObj, lv_color_hex(color), 0);
  lv_label_set_text(toastLbl, text);
  bool undo = withUndo && lastUuid[0] && millis() < undoUntil;
  if (undo) lv_obj_remove_flag(toastUndo, LV_OBJ_FLAG_HIDDEN);
  else lv_obj_add_flag(toastUndo, LV_OBJ_FLAG_HIDDEN);
  lv_obj_set_width(toastLbl, undo ? 200 : 296);
  lv_obj_remove_flag(toastObj, LV_OBJ_FLAG_HIDDEN);
  uint32_t until = millis() + (kind == T_ERR ? TOAST_MS * 2 : TOAST_MS);
  toastUntil = undo && undoUntil > until ? undoUntil : until;
}

static void onUndo(lv_event_t*) {
  if (!lastUuid[0]) return;
  undoUntil = 0;
  if (queueRemoveUuid(lastUuid)) {           // never left the kiosk: just drop it
    lastUuid[0] = 0;
    awaitingResult = false;
    toast("Undone (it was not sent yet)", T_OK, false);
    chirpOk();
    return;
  }
  netRequest(REQ_UNDO, 0, lastUuid);
  toast("Undoing...", T_INFO, false);
}

// ── Writing an event ───────────────────────────────────────────────────────

static void submit(int batchId, const char* label, const char* action, const char* key = nullptr,
                   long value = 0) {
  JsonDocument e;
  String uuid = newUuid();
  e["uuid"] = uuid;
  if (netTimeSynced()) {
    e["ts"] = isoUtcNow();
  } else {                                   // dated later from uptime (see net.cpp)
    e["boot"] = netBootCount();
    e["ms"] = millis();
  }
  e["batch_id"] = batchId;
  e["action"] = action;
  JsonObject p = e["params"].to<JsonObject>();
  if (key) p[key] = value;
  String line;
  serializeJson(e, line);
  if (!queueAppend(line)) {
    toast("Kiosk queue is full - nothing saved. Check the tracker PC.", T_ERR, false);
    toneError();
    return;
  }
  strlcpy(lastUuid, uuid.c_str(), sizeof lastUuid);
  lastBatch = batchId;
  awaitingResult = true;
  undoUntil = millis() + UNDO_MS;
  char msg[64];
  snprintf(msg, sizeof msg, "%s: saving...", label);
  toast(msg, T_INFO, true);
  netRequest(REQ_FLUSH);
}

// ── Overlays: confirm, choice, keypad ──────────────────────────────────────

static void closeOverlay() {
  if (overlay) lv_obj_delete(overlay);
  overlay = nullptr;
}

static lv_obj_t* openOverlay() {
  closeOverlay();
  overlay = lv_obj_create(lv_layer_top());
  lv_obj_set_size(overlay, SCREEN_W, SCREEN_H);
  lv_obj_set_pos(overlay, 0, 0);
  lv_obj_set_style_bg_color(overlay, lv_color_hex(0x000000), 0);
  lv_obj_set_style_bg_opa(overlay, LV_OPA_90, 0);
  lv_obj_set_style_border_width(overlay, 0, 0);
  lv_obj_set_style_radius(overlay, 0, 0);
  lv_obj_set_style_pad_all(overlay, 8, 0);
  lv_obj_add_flag(overlay, LV_OBJ_FLAG_CLICKABLE);   // block taps to the screen below
  return overlay;
}

static int pendingAct = -1;      // index into blk.act

static void onCancel(lv_event_t*) { closeOverlay(); pendingAct = -1; }

static void onConfirmYes(lv_event_t*) {
  closeOverlay();
  if (pendingAct < 0) return;
  submit(blk.id, blk.label, blk.act[pendingAct].id);
  pendingAct = -1;
}

static void openConfirm(int i) {
  pendingAct = i;
  lv_obj_t* o = openOverlay();
  char q[96];
  snprintf(q, sizeof q, "%s:\n%s?", blk.label, blk.act[i].label);
  lv_obj_t* l = label(o, q, F28, 0xffffff, 300);
  lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_align(l, LV_ALIGN_TOP_MID, 0, 20);
  lv_obj_t* no = button(o, "Cancel", onCancel, nullptr, 140, 60);
  lv_obj_align(no, LV_ALIGN_BOTTOM_LEFT, 0, 0);
  lv_obj_t* yes = button(o, "Yes", onConfirmYes, nullptr, 140, 60,
                         blk.act[i].danger ? C_DANGER : C_OK);
  lv_obj_align(yes, LV_ALIGN_BOTTOM_RIGHT, 0, 0);
}

static void onChoice(lv_event_t* e) {
  int opt = UDI(e);
  closeOverlay();
  if (pendingAct < 0) return;
  Action& a = blk.act[pendingAct];
  submit(blk.id, blk.label, a.id, a.field, a.optVal[opt]);
  pendingAct = -1;
}

static void openChoice(int i) {
  pendingAct = i;
  lv_obj_t* o = openOverlay();
  char t[64];
  snprintf(t, sizeof t, "%s: %s", blk.label, blk.act[i].label);
  label(o, t, F20);
  lv_obj_t* c = column(o);
  lv_obj_align(c, LV_ALIGN_TOP_LEFT, 0, 30);
  lv_obj_set_height(c, 150);
  lv_obj_add_flag(c, LV_OBJ_FLAG_SCROLLABLE);
  for (int k = 0; k < blk.act[i].nOpt; k++)
    button(c, blk.act[i].optLabel[k], onChoice, UD(k), 146, 52);
  lv_obj_t* no = button(o, "Cancel", onCancel, nullptr, 300, 48);
  lv_obj_align(no, LV_ALIGN_BOTTOM_MID, 0, 0);
}

// Keypad (harvest grams)
static char kpBuf[7] = "";
static lv_obj_t* kpValue;

static void kpShow() {
  char t[16];
  snprintf(t, sizeof t, "%s g", kpBuf[0] ? kpBuf : "0");
  lv_label_set_text(kpValue, t);
}

static void onKey(lv_event_t* e) {
  int k = UDI(e);                     // 0-9 digit, 10 backspace, 11 clear
  size_t n = strlen(kpBuf);
  if (k <= 9) {
    if (n == 0 && k == 0) return;
    if (n < 5) { kpBuf[n] = '0' + k; kpBuf[n + 1] = 0; }
  } else if (k == 10) {
    if (n) kpBuf[n - 1] = 0;
  } else {
    kpBuf[0] = 0;
  }
  kpShow();
}

static void onKeypadOk(lv_event_t*) {
  if (pendingAct < 0) return;
  Action& a = blk.act[pendingAct];
  long g = atol(kpBuf);
  if (g < a.min || g > a.max) {
    char m[48];
    snprintf(m, sizeof m, "Enter %d to %d g", a.min, a.max);
    lv_label_set_text(kpValue, m);
    toneError();
    return;
  }
  closeOverlay();
  submit(blk.id, blk.label, a.id, "grams", g);
  pendingAct = -1;
}

static void openKeypad(int i) {
  pendingAct = i;
  kpBuf[0] = 0;
  lv_obj_t* o = openOverlay();
  lv_obj_set_style_pad_all(o, 4, 0);
  char t[48];
  snprintf(t, sizeof t, "%s\n%s", blk.label, blk.act[i].label);
  lv_obj_t* title = label(o, t, F20, 0xffffff, 110);
  lv_obj_align(title, LV_ALIGN_TOP_LEFT, 0, 0);
  kpValue = label(o, "0 g", F28, 0xf4d03f, 116);
  lv_obj_align(kpValue, LV_ALIGN_TOP_LEFT, 0, 56);
  lv_obj_t* ok = button(o, LV_SYMBOL_OK " Save", onKeypadOk, nullptr, 112, 60, C_OK);
  lv_obj_align(ok, LV_ALIGN_BOTTOM_LEFT, 0, -54);
  lv_obj_t* no = button(o, "Cancel", onCancel, nullptr, 112, 48);
  lv_obj_align(no, LV_ALIGN_BOTTOM_LEFT, 0, 0);
  static const char* keys[12] = {"7", "8", "9", "4", "5", "6", "1", "2", "3", LV_SYMBOL_BACKSPACE, "0", "C"};
  static const int vals[12] = {7, 8, 9, 4, 5, 6, 1, 2, 3, 10, 0, 11};
  for (int k = 0; k < 12; k++) {
    lv_obj_t* b = button(o, keys[k], onKey, UD(vals[k]), 62, 54, C_BTN, F28);
    lv_obj_set_pos(b, 120 + (k % 3) * 66, (k / 3) * 58);
  }
}

// ── Screens ────────────────────────────────────────────────────────────────

static void onDue(lv_event_t* e) {
  detailId = UDI(e);
  blk.loaded = false;
  netRequest(REQ_DETAIL, detailId);
  showScreen(SCR_DETAIL);
}

static uint32_t sevColor(const char* sev) {
  if (!strcmp(sev, "critical")) return C_DANGER;
  if (!strcmp(sev, "warning")) return C_WARN;
  return C_INFO;
}

static void renderHome() {
  if (!homeLoaded) {
    label(content, netWifiUp() ? "Loading from the tracker..." : "Connecting to Wi-Fi...", F20);
    return;
  }
  lv_obj_t* box = lv_obj_create(content);
  lv_obj_set_size(box, lv_pct(100), 74);
  lv_obj_set_style_bg_color(box, lv_color_hex(C_PANEL), 0);
  lv_obj_set_style_pad_all(box, 4, 0);
  lv_obj_set_style_border_width(box, 0, 0);
  label(box, summary[0] ? summary : "No briefing for today yet.", F14, 0xdfe6e9, 290);
  char h[40];
  snprintf(h, sizeof h, "Due today (%d)   %d active", nDue, activeCount);
  label(content, h, F14, C_MUTED);
  if (!nDue) label(content, "Nothing due. Nice.", F20, 0x58d68d);
  for (int i = 0; i < nDue; i++) {
    char t[84];
    snprintf(t, sizeof t, "%s  %s", due[i].label, due[i].text);
    button(content, t, onDue, UD(due[i].batchId), 300, 48, sevColor(due[i].sev), F14, true);
  }
}

static void onBatch(lv_event_t* e) {
  int idx = UDI(e);
  if (screen == SCR_PICK) {                  // Quick log: this block gets the care action
    int c = quickCare;
    showScreen(SCR_QUICK);
    if (c >= 0) submit(batches[idx].id, batches[idx].label, care[c].id);
    return;
  }
  detailId = batches[idx].id;
  blk.loaded = false;
  netRequest(REQ_DETAIL, detailId);
  showScreen(SCR_DETAIL);
}

static void renderBatchList() {
  if (nBatches < 0) { label(content, "Loading blocks...", F20); return; }
  if (nBatches == 0) { label(content, "No active blocks.", F20); return; }
  if (screen == SCR_PICK) {
    char t[48];
    snprintf(t, sizeof t, "%s: which block?", care[quickCare].label);
    label(content, t, F20, 0xf4d03f);
  }
  for (int i = 0; i < nBatches; i++) {
    char t[96], d[12] = "";
    if (batches[i].days >= 0) snprintf(d, sizeof d, " %dd", batches[i].days);
    snprintf(t, sizeof t, "%s   %s%s\n%s - %s", batches[i].label, batches[i].state, d,
             batches[i].species, batches[i].loc);
    button(content, t, onBatch, UD(i), 300, 48, C_BTN, F14, true);
  }
}

static void onAction(lv_event_t* e) {
  int i = UDI(e);
  Action& a = blk.act[i];
  if (!strcmp(a.input, "grams")) openKeypad(i);
  else if (!strcmp(a.input, "choice")) openChoice(i);
  else if (a.confirm) openConfirm(i);
  else submit(blk.id, blk.label, a.id);
}

static void onDetailCare(lv_event_t* e) {
  int i = UDI(e);
  submit(blk.id, blk.label, blk.care[i].id);
}

static void renderDetail() {
  if (!blk.loaded || blk.id != detailId) { label(content, "Loading block...", F20); return; }
  char h[160];
  snprintf(h, sizeof h, "%s  %s %dd\n%s - %s - %d flush%s, %d g", blk.label, blk.state,
           blk.days < 0 ? 0 : blk.days, blk.species, blk.loc, blk.flushes,
           blk.flushes == 1 ? "" : "es", blk.yieldG);
  label(content, h, F14, 0xffffff, 300);
  if (blk.note[0]) label(content, blk.note, F14, C_MUTED, 300);
  if (!blk.nAct && !blk.nCare) label(content, "This block is closed.", F20);
  lv_obj_t* row = column(content);
  for (int i = 0; i < blk.nAct; i++)
    button(row, blk.act[i].label, onAction, UD(i), 146, 52,
           blk.act[i].danger ? C_DANGER : C_OK);
  lv_obj_t* row2 = column(content);
  for (int i = 0; i < blk.nCare; i++)
    button(row2, blk.care[i].label, onDetailCare, UD(i), 96, 48, C_INFO, F14);
}

static void onQuickCare(lv_event_t* e) {
  quickCare = UDI(e);
  if (nBatches <= 0) netRequest(REQ_BATCHES);
  showScreen(SCR_PICK);
}

static void renderQuick() {
  label(content, "Quick log: pick what you did, then the block.", F14, C_MUTED, 300);
  if (!nCare) label(content, "Loading...", F20);
  for (int i = 0; i < nCare; i++) button(content, care[i].label, onQuickCare, UD(i), 300, 50, C_INFO);
}

static void onSyncNow(lv_event_t*) {
  netRequest(REQ_FLUSH);
  netRequest(REQ_HOME);
  netRequest(REQ_BATCHES);
  toast("Syncing...", T_INFO, false);
}
static void onOtaNow(lv_event_t*) { netRequest(REQ_OTA); toast("Checking for an update...", T_INFO, false); }
static void onRecal(lv_event_t*) { calRequested = true; }

static void renderMore() {
  char t[420];
  time_t ls = netLastSync();
  char sync[24] = "never";
  if (ls) { struct tm tm; localtime_r(&ls, &tm); strftime(sync, sizeof sync, "%b %d %H:%M", &tm); }
  snprintf(t, sizeof t,
           "Firmware %s\nUpdate: %s\nHost %s   IP %s\nWi-Fi %d dBm   Server %s\nTracker %s\n"
           "Last sync %s\nQueued %d on %s\nLight sensor %d   Backlight %d",
           FW_VERSION, otaStatus().c_str(), netHostname().c_str(), netIp().c_str(), netRssi(),
           netServerOk() ? "ok" : "unreachable", netBaseUrl().length() ? netBaseUrl().c_str() : "-",
           sync, queueDepth(), queueOnSd() ? "SD card" : "flash (no SD card)", ldrRaw(),
           backlightLevel());
  label(content, t, F14, 0xdfe6e9, 300);
  lv_obj_t* row = column(content);
  button(row, "Sync now", onSyncNow, nullptr, 146, 48);
  button(row, "Check update", onOtaNow, nullptr, 146, 48);
  button(row, "Recalibrate touch", onRecal, nullptr, 300, 48);
}

static void render() {
  lv_obj_clean(content);
  lv_obj_scroll_to_y(content, 0, LV_ANIM_OFF);
  switch (screen) {
    case SCR_HOME: renderHome(); break;
    case SCR_BATCHES: case SCR_PICK: renderBatchList(); break;
    case SCR_DETAIL: renderDetail(); break;
    case SCR_QUICK: renderQuick(); break;
    case SCR_MORE: renderMore(); break;
  }
  int active = screen == SCR_HOME ? 0 : (screen == SCR_QUICK || screen == SCR_PICK) ? 2
             : screen == SCR_MORE ? 3 : 1;
  for (int i = 0; i < 4; i++)
    lv_obj_set_style_bg_color(tabs[i], lv_color_hex(i == active ? 0x2874a6 : C_PANEL), 0);
}

static void showScreen(Screen s) {
  screen = s;
  closeOverlay();
  render();
}

static void onTab(lv_event_t* e) {
  static const Screen map[4] = {SCR_HOME, SCR_BATCHES, SCR_QUICK, SCR_MORE};
  Screen s = map[UDI(e)];
  if (s == SCR_HOME) netRequest(REQ_HOME);
  if (s == SCR_BATCHES) netRequest(REQ_BATCHES);
  showScreen(s);
}

// Hidden gesture: hold the clock for 3 s to recalibrate touch.
static uint32_t clockPressAt = 0;
static void onClock(lv_event_t* e) {
  lv_event_code_t c = lv_event_get_code(e);
  if (c == LV_EVENT_PRESSED) clockPressAt = millis();
  else if (c == LV_EVENT_PRESSING && clockPressAt && millis() - clockPressAt > 3000) {
    clockPressAt = 0;
    calRequested = true;
  } else if (c == LV_EVENT_RELEASED) clockPressAt = 0;
}

// ── Parsing server replies ─────────────────────────────────────────────────

static void parseHome(const char* body) {
  JsonDocument d;
  if (deserializeJson(d, body)) return;
  strlcpy(summary, d["briefing"]["summary"] | "", sizeof summary);
  strlcpy(briefDate, d["briefing"]["date"] | "", sizeof briefDate);
  activeCount = d["active_count"] | 0;
  nDue = 0;
  for (JsonObject x : d["due"].as<JsonArray>()) {
    if (nDue >= 8) break;
    DueRow& r = due[nDue++];
    r.batchId = x["batch_id"] | 0;
    strlcpy(r.label, x["label"] | "", sizeof r.label);
    strlcpy(r.text, x["text"] | "", sizeof r.text);
    strlcpy(r.sev, x["sev"] | "info", sizeof r.sev);
  }
  nCare = 0;
  for (JsonObject x : d["quick_actions"].as<JsonArray>()) {
    if (nCare >= 4) break;
    strlcpy(care[nCare].id, x["id"] | "", sizeof care[0].id);
    strlcpy(care[nCare].label, x["label"] | "", sizeof care[0].label);
    nCare++;
  }
  homeLoaded = true;
}

static void parseBatches(const char* body) {
  JsonDocument d;
  if (deserializeJson(d, body)) return;
  nBatches = 0;
  for (JsonObject x : d["batches"].as<JsonArray>()) {
    if (nBatches >= 40) break;
    BatchRow& r = batches[nBatches++];
    r.id = x["id"] | 0;
    strlcpy(r.label, x["label"] | "", sizeof r.label);
    strlcpy(r.species, x["species"] | "", sizeof r.species);
    strlcpy(r.state, x["state_label"] | "", sizeof r.state);
    r.days = x["days"].isNull() ? -1 : x["days"].as<int>();
    strlcpy(r.loc, x["loc"] | "", sizeof r.loc);
  }
}

static void parseDetail(const char* body) {
  JsonDocument d;
  if (deserializeJson(d, body)) return;
  Detail& t = blk;
  t = Detail{};
  t.id = d["id"] | 0;
  strlcpy(t.label, d["label"] | "", sizeof t.label);
  strlcpy(t.species, d["species"] | "", sizeof t.species);
  strlcpy(t.state, d["state_label"] | "", sizeof t.state);
  t.days = d["days"].isNull() ? -1 : d["days"].as<int>();
  strlcpy(t.loc, d["loc"] | "", sizeof t.loc);
  t.flushes = d["flushes"] | 0;
  t.yieldG = d["yield_g"] | 0;
  strlcpy(t.note, d["last_note"] | "", sizeof t.note);
  for (JsonObject a : d["actions"].as<JsonArray>()) {
    if (t.nAct >= 8) break;
    Action& x = t.act[t.nAct++];
    strlcpy(x.id, a["id"] | "", sizeof x.id);
    strlcpy(x.label, a["label"] | "", sizeof x.label);
    x.confirm = a["confirm"] | false;
    x.danger = strcmp(a["style"] | "", "danger") == 0;
    strlcpy(x.input, a["input"]["type"] | "", sizeof x.input);
    x.min = a["input"]["min"] | 1;
    x.max = a["input"]["max"] | 20000;
    strlcpy(x.field, a["input"]["field"] | "", sizeof x.field);
    for (JsonObject o : a["input"]["options"].as<JsonArray>()) {
      if (x.nOpt >= 8) break;
      x.optVal[x.nOpt] = o["value"] | 0;
      strlcpy(x.optLabel[x.nOpt], o["label"] | "", sizeof x.optLabel[0]);
      x.nOpt++;
    }
  }
  for (JsonObject c : d["quick_actions"].as<JsonArray>()) {
    if (t.nCare >= 4) break;
    strlcpy(t.care[t.nCare].id, c["id"] | "", sizeof t.care[0].id);
    strlcpy(t.care[t.nCare].label, c["label"] | "", sizeof t.care[0].label);
    t.nCare++;
  }
  t.loaded = true;
}

static void refreshAfterWrite() {
  netRequest(REQ_HOME);
  netRequest(REQ_BATCHES);
  if (screen == SCR_DETAIL && detailId) netRequest(REQ_DETAIL, detailId);
}

static void handleResults(const char* body) {
  JsonDocument d;
  if (deserializeJson(d, body)) return;
  bool anyOk = false;
  for (JsonObject r : d["results"].as<JsonArray>()) {
    const char* st = r["status"] | "";
    const char* uid = r["uuid"] | "";
    const char* msg = r["message"] | "";
    const char* err = r["error"]["message"] | "";
    bool mine = lastUuid[0] && !strcmp(uid, lastUuid);
    if (!strcmp(st, "ok")) anyOk = true;
    if (mine) {
      awaitingResult = false;
      if (!strcmp(st, "ok")) { toast(msg, T_OK, true); chirpOk(); }
      else if (!strcmp(st, "duplicate")) toast("Already saved.", T_OK, false);
      else if (!strcmp(st, "retry")) { toast("Kept on the kiosk; will retry.", T_INFO, true); chirpQueued(); }
      else { lastUuid[0] = 0; toast(err[0] ? err : "Not saved.", T_ERR, false); toneError(); }
    } else if (!strcmp(st, "rejected")) {
      char m[96];
      snprintf(m, sizeof m, "A queued entry was refused: %s", err);
      toast(m, T_ERR, false);
      toneError();
    }
  }
  if (anyOk) refreshAfterWrite();
}

static void handleUndo(const NetResp& r) {
  if (r.http == 200) {
    toast("Undone.", T_OK, false);
    chirpOk();
    lastUuid[0] = 0;
    refreshAfterWrite();
    return;
  }
  JsonDocument d;
  const char* m = "Undo failed; fix it on the PC.";
  if (r.body && !deserializeJson(d, r.body) && d["error"]["message"].is<const char*>())
    m = d["error"]["message"];
  else if (r.http < 0) m = "Can't reach the tracker; undo on the PC.";
  toast(m, T_ERR, false);
  toneError();
}

static void handle(NetResp& r) {
  switch (r.type) {
    case RESP_HOME: parseHome(r.body); if (screen == SCR_HOME || screen == SCR_QUICK) render(); break;
    case RESP_BATCHES: parseBatches(r.body); if (screen == SCR_BATCHES || screen == SCR_PICK) render(); break;
    case RESP_DETAIL: if (r.id == detailId) { parseDetail(r.body); if (screen == SCR_DETAIL) render(); } break;
    case RESP_RESULTS: if (r.body) handleResults(r.body); break;
    case RESP_QUEUED:
      if (awaitingResult) {
        awaitingResult = false;
        char m[64];
        snprintf(m, sizeof m, "Saved on the kiosk (%d queued); will send.", queueDepth());
        toast(m, T_INFO, true);
        chirpQueued();
      }
      break;
    case RESP_UNDO: handleUndo(r); break;
    case RESP_FAIL:
      if (r.http == 404 && screen == SCR_DETAIL) {
        lv_obj_clean(content);
        label(content, "That block is no longer in the tracker.", F20, 0xffffff, 300);
      }
      break;
  }
  free(r.body);
}

// ── Status bar ─────────────────────────────────────────────────────────────

static void drawBar() {
  bool up = netWifiUp();
  int rs = netRssi();
  uint32_t wc = !up ? C_DANGER : rs > -60 ? 0x58d68d : rs > -72 ? 0xf4d03f : 0xe67e22;
  lv_label_set_text(lblWifi, up ? LV_SYMBOL_WIFI : LV_SYMBOL_WIFI " x");
  lv_obj_set_style_text_color(lblWifi, lv_color_hex(wc), 0);
  lv_label_set_text(lblSrv, netServerOk() ? "Online" : "Offline");
  lv_obj_set_style_text_color(lblSrv, lv_color_hex(netServerOk() ? 0x58d68d : 0xe74c3c), 0);
  time_t ls = netLastSync();
  char t[24] = "sync -";
  if (ls) { struct tm tm; localtime_r(&ls, &tm); strftime(t, sizeof t, "sync %H:%M", &tm); }
  lv_label_set_text(lblSync, t);
  int q = queueDepth();
  snprintf(t, sizeof t, "Q %d", q);
  lv_label_set_text(lblQueue, t);
  lv_obj_set_style_text_color(lblQueue, lv_color_hex(q ? 0xf5b041 : C_MUTED), 0);
  if (netTimeSynced()) {
    time_t now = time(nullptr);
    struct tm tm;
    localtime_r(&now, &tm);
    strftime(t, sizeof t, "%H:%M", &tm);
  } else {
    strcpy(t, "--:--");
  }
  lv_label_set_text(lblClock, t);
}

// ── Setup and tick ─────────────────────────────────────────────────────────

void uiBegin() {
  lv_obj_t* scr = lv_screen_active();
  lv_obj_set_style_bg_color(scr, lv_color_hex(C_BG), 0);
  lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);

  bar = lv_obj_create(scr);
  lv_obj_set_size(bar, SCREEN_W, BAR_H);
  lv_obj_set_pos(bar, 0, 0);
  lv_obj_set_style_bg_color(bar, lv_color_hex(C_PANEL), 0);
  lv_obj_set_style_border_width(bar, 0, 0);
  lv_obj_set_style_radius(bar, 0, 0);
  lv_obj_set_style_pad_all(bar, 2, 0);
  lv_obj_remove_flag(bar, LV_OBJ_FLAG_SCROLLABLE);
  lblWifi = label(bar, LV_SYMBOL_WIFI);
  lv_obj_align(lblWifi, LV_ALIGN_LEFT_MID, 2, 0);
  lblSrv = label(bar, "Offline");
  lv_obj_align(lblSrv, LV_ALIGN_LEFT_MID, 30, 0);
  lblSync = label(bar, "sync -", F14, C_MUTED);
  lv_obj_align(lblSync, LV_ALIGN_CENTER, 6, 0);
  lblQueue = label(bar, "Q 0", F14, C_MUTED);
  lv_obj_align(lblQueue, LV_ALIGN_RIGHT_MID, -56, 0);
  lblClock = label(bar, "--:--");
  lv_obj_align(lblClock, LV_ALIGN_RIGHT_MID, -2, 0);
  lv_obj_add_flag(lblClock, LV_OBJ_FLAG_CLICKABLE);
  lv_obj_set_ext_click_area(lblClock, 10);
  lv_obj_add_event_cb(lblClock, onClock, LV_EVENT_ALL, nullptr);

  content = lv_obj_create(scr);
  lv_obj_set_size(content, SCREEN_W, CONTENT_H);
  lv_obj_set_pos(content, 0, BAR_H);
  lv_obj_set_style_bg_color(content, lv_color_hex(C_BG), 0);
  lv_obj_set_style_border_width(content, 0, 0);
  lv_obj_set_style_radius(content, 0, 0);
  lv_obj_set_style_pad_all(content, 6, 0);
  lv_obj_set_style_pad_row(content, 6, 0);
  lv_obj_set_flex_flow(content, LV_FLEX_FLOW_COLUMN);
  lv_obj_set_scroll_dir(content, LV_DIR_VER);

  static const char* names[4] = {LV_SYMBOL_HOME " Home", LV_SYMBOL_LIST " Blocks", LV_SYMBOL_EDIT " Quick",
                                 LV_SYMBOL_SETTINGS " More"};
  for (int i = 0; i < 4; i++) {
    tabs[i] = button(scr, names[i], onTab, UD(i), SCREEN_W / 4 - 2, TAB_H - 2, C_PANEL, F14);
    lv_obj_set_pos(tabs[i], i * (SCREEN_W / 4) + 1, SCREEN_H - TAB_H + 1);
  }

  toastObj = lv_obj_create(lv_layer_top());
  lv_obj_set_size(toastObj, SCREEN_W - 8, 58);
  lv_obj_set_pos(toastObj, 4, SCREEN_H - TAB_H - 62);
  lv_obj_set_style_radius(toastObj, 8, 0);
  lv_obj_set_style_border_width(toastObj, 0, 0);
  lv_obj_set_style_pad_all(toastObj, 4, 0);
  lv_obj_remove_flag(toastObj, LV_OBJ_FLAG_SCROLLABLE);
  toastLbl = label(toastObj, "", F14, 0xffffff, 296);
  lv_obj_align(toastLbl, LV_ALIGN_LEFT_MID, 2, 0);
  toastUndo = button(toastObj, "Undo", onUndo, nullptr, 88, 48, 0x7d3c98);
  lv_obj_align(toastUndo, LV_ALIGN_RIGHT_MID, 0, 0);
  lv_obj_add_flag(toastObj, LV_OBJ_FLAG_HIDDEN);

  showScreen(SCR_HOME);
  drawBar();
}

void uiTick() {
  NetResp r;
  while (netPoll(r)) handle(r);

  uint32_t now = millis();
  if (now - lastBarDraw > 1000) { lastBarDraw = now; drawBar(); }

  if (!lv_obj_has_flag(toastObj, LV_OBJ_FLAG_HIDDEN)) {
    if (now > toastUntil) lv_obj_add_flag(toastObj, LV_OBJ_FLAG_HIDDEN);
    else if (now > undoUntil && !lv_obj_has_flag(toastUndo, LV_OBJ_FLAG_HIDDEN)) {
      lv_obj_add_flag(toastUndo, LV_OBJ_FLAG_HIDDEN);
      lv_obj_set_width(toastLbl, 296);
    }
  }

  // First load as soon as Wi-Fi is up, then every 5 min and on wake.
  if (!homeLoaded && netWifiUp() && now - lastHomeTry > 10000) {
    lastHomeTry = now;
    netRequest(REQ_HOME);
    netRequest(REQ_BATCHES);
    if (screen == SCR_HOME) render();
  }
  if (now - lastRefresh > REFRESH_MS) {
    lastRefresh = now;
    netRequest(REQ_HOME);
    netRequest(REQ_BATCHES);
  }
  bool asleep = screenAsleep();
  if (wasAsleep && !asleep) {
    lastRefresh = now;
    netRequest(REQ_HOME);
    netRequest(REQ_BATCHES);
    showScreen(SCR_HOME);
  }
  wasAsleep = asleep;

  if (calRequested) {
    calRequested = false;
    touchCalibrate();
    lv_obj_invalidate(lv_screen_active());
    lv_obj_invalidate(lv_layer_top());
  }
}
