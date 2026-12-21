#include "net.h"
#include <ArduinoJson.h>
#include <ArduinoOTA.h>
#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <esp_mac.h>
#include <esp_random.h>
#include "config.h"
#include "evqueue.h"
#include "ota.h"
#include "touch.h"
#include "secrets.h"
#ifdef USE_HUBCLIENT
#include <HubClient.h>
#endif

struct NetReq {
  ReqType type;
  int id;
  char uuid[37];
};

static QueueHandle_t reqQ, respQ;
static WebServer web(80);
static String hostname, baseUrl;
static volatile bool serverOk = false;
static volatile time_t lastSync = 0;
static volatile int rssi = 0;
static uint32_t bootCount = 0;
static int flushBatch = FLUSH_BATCH;
static uint32_t lastResolve = 0;

bool netWifiUp() { return WiFi.status() == WL_CONNECTED; }
int netRssi() { return rssi; }
bool netServerOk() { return serverOk; }
time_t netLastSync() { return lastSync; }
bool netTimeSynced() { return time(nullptr) > 1700000000; }
uint32_t netBootCount() { return bootCount; }
String netHostname() { return hostname; }
String netIp() { return netWifiUp() ? WiFi.localIP().toString() : String("-"); }
String netBaseUrl() { return baseUrl; }

String isoUtcNow() {
  time_t now = time(nullptr);
  struct tm t;
  gmtime_r(&now, &t);
  char buf[24];
  strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &t);
  return buf;
}

String newUuid() {
  uint8_t b[16];
  esp_fill_random(b, sizeof b);
  b[6] = (b[6] & 0x0F) | 0x40;   // version 4
  b[8] = (b[8] & 0x3F) | 0x80;   // variant
  char s[37];
  snprintf(s, sizeof s, "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
           b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10], b[11], b[12], b[13],
           b[14], b[15]);
  return s;
}

// ── Server address (mDNS for .local names, so no IP is hard-coded) ──────────

static void resolveServer() {
  String url = KIOSK_SERVER;
  int hs = url.indexOf("://") + 3;
  int pe = url.indexOf('/', hs);
  String hostport = pe < 0 ? url.substring(hs) : url.substring(hs, pe);
  int colon = hostport.indexOf(':');
  String host = colon < 0 ? hostport : hostport.substring(0, colon);
  String port = colon < 0 ? "" : hostport.substring(colon);
  if (!host.endsWith(".local")) {
    baseUrl = url.substring(0, pe < 0 ? url.length() : pe);
    return;
  }
  lastResolve = millis();
  IPAddress ip = MDNS.queryHost(host.substring(0, host.length() - 6), 2000);
  if (ip != IPAddress(0, 0, 0, 0)) baseUrl = url.substring(0, hs) + ip.toString() + port;
}

// ── HTTP ───────────────────────────────────────────────────────────────────

static int call(const char* method, const String& path, const String* body, String& out) {
  if (!netWifiUp()) return -1;
  if (baseUrl.isEmpty() || (!serverOk && millis() - lastResolve > 60000)) resolveServer();
  if (baseUrl.isEmpty()) return -2;
  WiFiClient client;
  HTTPClient http;
  http.setConnectTimeout(3000);
  http.setTimeout(6000);
  if (!http.begin(client, baseUrl + path)) return -3;
  http.addHeader("Authorization", "Bearer " KIOSK_TOKEN);
  int code;
  if (body) {
    http.addHeader("Content-Type", "application/json");
    code = http.sendRequest(method, (uint8_t*)body->c_str(), body->length());
  } else {
    code = http.sendRequest(method);
  }
  if (code > 0) out = http.getString();
  http.end();
  serverOk = code > 0 && code < 500;
  if (code == 200) lastSync = time(nullptr);
  return code;
}

int netHttpGetStream(const String& path, HTTPClient& http, WiFiClient& client) {
  if (baseUrl.isEmpty()) return -2;
  http.setConnectTimeout(3000);
  http.setTimeout(10000);
  if (!http.begin(client, baseUrl + path)) return -3;
  http.addHeader("Authorization", "Bearer " KIOSK_TOKEN);
  return http.GET();
}

static void reply(RespType t, int http, const String& body, int id = 0, const char* uuid = nullptr) {
  NetResp r{};
  r.type = t;
  r.http = http;
  r.id = id;
  if (uuid) strlcpy(r.uuid, uuid, sizeof r.uuid);
  r.body = body.length() ? strdup(body.c_str()) : nullptr;
  if (xQueueSend(respQ, &r, 0) != pdTRUE) free(r.body);
}

static void getAndReply(const String& path, RespType t, int id = 0) {
  String out;
  int code = call("GET", path, nullptr, out);
  reply(code == 200 ? t : RESP_FAIL, code, code == 200 ? out : String(), id);
}

// ── Offline queue replay ───────────────────────────────────────────────────

// Sends the oldest events. Returns true when the server answered and the queue shrank.
static bool flushOnce() {
  if (!netTimeSynced()) return false;   // contract: nothing is sent before NTP sync
  String lines[FLUSH_BATCH];
  int n = queuePeek(lines, flushBatch);
  if (!n) return false;
  JsonDocument out;
  JsonArray evs = out["events"].to<JsonArray>();
  time_t now = time(nullptr);
  for (int i = 0; i < n; i++) {
    JsonDocument e;
    if (deserializeJson(e, lines[i])) continue;
    if (e["ts"].isNull()) {
      // Logged before the clock was set: date it from this boot's uptime when we can.
      time_t ts = now;
      if (e["boot"] == bootCount) ts = now - (long)((millis() - e["ms"].as<uint32_t>()) / 1000);
      struct tm t;
      gmtime_r(&ts, &t);
      char buf[24];
      strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &t);
      e["ts"] = buf;
    }
    e.remove("boot");
    e.remove("ms");
    evs.add(e);
  }
  String body;
  serializeJson(out, body);
  String resp;
  int code = call("POST", "/api/kiosk/events", &body, resp);
  if (code == 200) {
    JsonDocument r;
    if (deserializeJson(r, resp)) return false;
    String done[FLUSH_BATCH];
    int nd = 0;
    for (JsonObject res : r["results"].as<JsonArray>()) {
      const char* st = res["status"] | "";
      // ok, duplicate and rejected are final; "retry" (busy, clock ahead) stays queued.
      if (strcmp(st, "retry") != 0 && res["uuid"].is<const char*>() && nd < FLUSH_BATCH)
        done[nd++] = res["uuid"].as<const char*>();
    }
    queueRemoveUuids(done, nd);
    flushBatch = FLUSH_BATCH;
    reply(RESP_RESULTS, code, resp);
    return nd > 0;
  }
  if (code == 413 && flushBatch > 1) flushBatch /= 2;
  if (code == 400 && n == 1) {
    // The server can't read this one event at all: drop it rather than block the queue.
    JsonDocument e;
    deserializeJson(e, lines[0]);
    String u = e["uuid"] | "";
    queueRemoveUuids(&u, 1);
    log_w("dropped unreadable queued event %s", u.c_str());
  } else if (code == 400) {
    flushBatch = 1;                     // find the bad one by sending singly
  }
  reply(RESP_QUEUED, code, String());
  return false;
}

static void flushAll() {
  for (int i = 0; i < 10 && queueDepth() > 0; i++)
    if (!flushOnce()) break;
}

// ── Task ───────────────────────────────────────────────────────────────────

static String statusPage() {
  String s = "<!doctype html><meta name=viewport content='width=device-width'>"
             "<a class=hublink href='/hub'>&larr; House Hub</a><h3>Mushroom kiosk</h3><pre>";
  s += "firmware " FW_VERSION "\nhost " + hostname + "\nip " + netIp() + "\nrssi " + String(rssi) +
       "\nserver " + baseUrl + (serverOk ? " ok" : " unreachable") + "\nqueued " +
       String(queueDepth()) + (queueOnSd() ? " (SD)" : " (NVS)") + "\nota " + otaStatus() + "\ntouch " + touchDebug() + "</pre>";
  return s;
}

static void netTask(void*) {
  uint32_t lastReplay = 0, lastOta = 0;
  bool firstOta = true;
  for (;;) {
    NetReq q;
    if (xQueueReceive(reqQ, &q, pdMS_TO_TICKS(50)) == pdTRUE) {
      switch (q.type) {
        case REQ_HOME: getAndReply("/api/kiosk/home", RESP_HOME); break;
        case REQ_BATCHES: getAndReply("/api/kiosk/batches", RESP_BATCHES); break;
        case REQ_DETAIL: getAndReply("/api/kiosk/batches/" + String(q.id), RESP_DETAIL, q.id); break;
        case REQ_FLUSH:
          if (!netTimeSynced()) reply(RESP_QUEUED, -4, String());
          else flushAll();
          lastReplay = millis();
          break;
        case REQ_UNDO: {
          String out;
          int code = call("DELETE", "/api/kiosk/events/" + String(q.uuid), nullptr, out);
          reply(RESP_UNDO, code, out, 0, q.uuid);
          break;
        }
        case REQ_OTA: otaCheck(); lastOta = millis(); break;
      }
    }
    uint32_t now = millis();
    if (queueDepth() > 0 && now - lastReplay > REPLAY_MS) {
      lastReplay = now;
      flushAll();
    }
    if (netWifiUp() && (firstOta ? now > OTA_FIRST_MS : now - lastOta > OTA_EVERY_MS)) {
      firstOta = false;
      lastOta = now;
      // A failed check (server not resolved yet, laptop asleep) tries again in 5 min, not 6 h.
      if (!otaCheck()) lastOta = now - OTA_EVERY_MS + OTA_RETRY_MS;
    }
    if (netWifiUp()) rssi = WiFi.RSSI();
    ArduinoOTA.handle();
    web.handleClient();
#ifdef USE_HUBCLIENT
    HubClient.loop();
#endif
  }
}

void netBegin() {
  Preferences p;
  p.begin("kiosk", false);
  bootCount = p.getUInt("boots", 0) + 1;
  p.putUInt("boots", bootCount);
  p.end();

  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);    // WiFi.macAddress() is junk before Wi-Fi starts on core 3
  char hn[16];
  snprintf(hn, sizeof hn, "esp32-%02x%02x", mac[4], mac[5]);   // house rule: name from the MAC
  hostname = hn;

  WiFi.mode(WIFI_STA);
  WiFi.setHostname(hn);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  configTzTime(TZ_CHICAGO, NTP_SERVER);
  MDNS.begin(hn);

  ArduinoOTA.setHostname(hn);
  ArduinoOTA.setPassword(OTA_PASSWORD);
  ArduinoOTA.begin();
  web.on("/", [] { web.send(200, "text/html", statusPage()); });
#ifdef USE_HUBCLIENT
  // ledPin -1: GPIO2 (HubClient's default) is the display's D/C line on the CYD.
  HubClient.begin(web, HUB_URL, hn, "mushroom kiosk",
                  [] { return String("queue ") + queueDepth() + (serverOk ? "" : ", server down"); }, -1);
#endif
  web.begin();

  reqQ = xQueueCreate(12, sizeof(NetReq));
  respQ = xQueueCreate(12, sizeof(NetResp));
  xTaskCreatePinnedToCore(netTask, "net", 12288, nullptr, 1, nullptr, 0);
}

void netRequest(ReqType t, int id, const char* uuid) {
  NetReq q{};
  q.type = t;
  q.id = id;
  if (uuid) strlcpy(q.uuid, uuid, sizeof q.uuid);
  xQueueSend(reqQ, &q, 0);
}

bool netPoll(NetResp& r) { return xQueueReceive(respQ, &r, 0) == pdTRUE; }
