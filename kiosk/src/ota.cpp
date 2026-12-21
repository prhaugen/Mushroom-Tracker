#include "ota.h"
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <Update.h>
#include <WiFi.h>
#include <esp_ota_ops.h>
#include <SHA2Builder.h>
#include "config.h"
#include "net.h"

// How rollback works (two layers):
// 1. Before rebooting into a new image we save "pending" = its version and "prev" =
//    the partition we came from. While pending matches the running version, each
//    boot counts a try; 3 tries without being marked healthy (a crash loop), or
//    60 s without becoming healthy, switches the boot partition back to "prev",
//    remembers the version as bad (never offered again) and reboots.
// 2. If the bootloader has app rollback enabled, the image is also PENDING_VERIFY
//    and is confirmed or rolled back through esp_ota_mark_app_*.
// "Healthy" = the UI has run for HEALTHY_AFTER_MS with Wi-Fi connected. It does not
// need the tracker PC, so a server outage never rolls back a good image.

extern "C" bool verifyRollbackLater() { return true; }   // we confirm the image ourselves

static char status[72] = "not checked yet";   // written by the net task, read by the UI
static void setStatus(const String& s) { strlcpy(status, s.c_str(), sizeof status); }
static bool pending = false;
static bool healthy = false;
static uint32_t bootMs = 0;

String otaStatus() { return String(status); }

static void rollBack(const char* why) {
  Preferences p;
  p.begin("kiosk", false);
  String prevLabel = p.getString("prev", "");
  p.putString("badver", p.getString("pending", ""));
  p.remove("pending");
  p.remove("tries");
  p.end();
  log_e("rolling back new firmware: %s", why);
  const esp_partition_t* running = esp_ota_get_running_partition();
  esp_ota_img_states_t st;
  if (esp_ota_get_state_partition(running, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY)
    esp_ota_mark_app_invalid_rollback_and_reboot();     // does not return on success
  const esp_partition_t* prev =
      prevLabel.length() ? esp_partition_find_first(ESP_PARTITION_TYPE_APP, ESP_PARTITION_SUBTYPE_ANY,
                                                    prevLabel.c_str())
                         : nullptr;
  if (prev) esp_ota_set_boot_partition(prev);
  delay(200);
  ESP.restart();
}

void otaBootCheck() {
  bootMs = millis();
  Preferences p;
  p.begin("kiosk", false);
  String pend = p.getString("pending", "");
  if (pend == FW_VERSION) {
    pending = true;
    int tries = p.getInt("tries", 0) + 1;
    p.putInt("tries", tries);
    p.end();
    if (tries > 3) rollBack("crash loop");
    setStatus("new version " FW_VERSION " on trial");
    return;
  }
  if (pend.length()) {
    // We are not the version we flashed: the bootloader already rolled it back.
    p.putString("badver", pend);
    p.remove("pending");
    p.remove("tries");
    setStatus("update " + pend + " failed; back on " FW_VERSION);
  }
  p.end();
  // A normal boot: make sure the bootloader keeps this image.
  esp_ota_mark_app_valid_cancel_rollback();
}

void otaHealthTick() {
  if (!pending || healthy) return;
  uint32_t up = millis() - bootMs;
  if (up > HEALTHY_AFTER_MS && WiFi.status() == WL_CONNECTED) {
    healthy = true;
    esp_ota_mark_app_valid_cancel_rollback();
    Preferences p;
    p.begin("kiosk", false);
    p.remove("pending");
    p.remove("tries");
    p.end();
    setStatus("updated to " FW_VERSION);
    return;
  }
  if (up > HEALTHY_WITHIN_MS) rollBack("not healthy within 60 s");
}

static bool newer(const String& a, const String& b) {   // a > b, both X.Y.Z
  int a1, a2, a3, b1, b2, b3;
  if (sscanf(a.c_str(), "%d.%d.%d", &a1, &a2, &a3) != 3) return false;
  if (sscanf(b.c_str(), "%d.%d.%d", &b1, &b2, &b3) != 3) return false;
  if (a1 != b1) return a1 > b1;
  if (a2 != b2) return a2 > b2;
  return a3 > b3;
}

bool otaCheck() {
  if (pending && !healthy) return true;            // don't stack updates on an untested image
  WiFiClient client;
  HTTPClient http;
  int code = netHttpGetStream("/api/kiosk/firmware?current=" FW_VERSION, http, client);
  if (code != 200) {
    http.end();
    setStatus("check failed (" + String(code) + ")");
    return false;
  }
  JsonDocument d;
  DeserializationError err = deserializeJson(d, http.getString());
  http.end();
  if (err) { setStatus("check failed (bad reply)"); return false; }
  String ver = d["version"] | "";
  String url = d["url"] | "";
  String sha = d["sha256"] | "";
  int size = d["size"] | 0;
  Preferences p;
  p.begin("kiosk", true);
  String bad = p.getString("badver", "");
  p.end();
  if (!(d["update"] | false) || !newer(ver, FW_VERSION)) { setStatus("up to date (" FW_VERSION ")"); return true; }
  if (ver == bad) { setStatus(ver + " failed before; skipped"); return true; }
  if (size <= 0 || sha.length() != 64 || !url.startsWith("/api/kiosk/firmware/")) {
    setStatus("bad update info");
    return true;
  }

  setStatus("downloading " + ver);
  WiFiClient c2;
  HTTPClient h2;
  code = netHttpGetStream(url, h2, c2);
  if (code != 200 || h2.getSize() != size || !Update.begin(size, U_FLASH)) {
    h2.end();
    setStatus("download failed (" + String(code) + ")");
    return true;
  }
  SHA256Builder hash;
  hash.begin();
  WiFiClient* s = h2.getStreamPtr();
  static uint8_t buf[2048];
  int got = 0;
  uint32_t lastData = millis();
  while (got < size && millis() - lastData < 15000) {
    int avail = s->available();
    if (avail <= 0) { delay(5); continue; }
    int n = s->readBytes(buf, min((int)sizeof buf, min(avail, size - got)));
    if (n <= 0) continue;
    hash.add(buf, n);
    if (Update.write(buf, n) != (size_t)n) break;
    got += n;
    lastData = millis();
  }
  h2.end();
  hash.calculate();
  String hex = hash.toString();
  if (got != size || !sha.equalsIgnoreCase(hex)) {
    Update.abort();
    setStatus(got != size ? "download incomplete" : "checksum mismatch; not installed");
    return true;
  }
  if (!Update.end(true)) {
    setStatus("flash write failed");
    return true;
  }
  Preferences w;
  w.begin("kiosk", false);
  w.putString("pending", ver);
  w.putString("prev", esp_ota_get_running_partition()->label);
  w.putInt("tries", 0);
  w.end();
  setStatus("installed " + ver + ", restarting");
  delay(500);
  ESP.restart();
  return true;
}
