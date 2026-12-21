#include "evqueue.h"
#include <FS.h>
#include <Preferences.h>
#include <SD.h>
#include <SPI.h>
#include "config.h"

static const char* QFILE = "/kiosk_queue.jsonl";
static const char* QTMP = "/kiosk_queue.tmp";
static const size_t NVS_MAX = 3800;      // one NVS string; about 25 events

static SPIClass sdSpi(VSPI);
static bool onSd = false;
static SemaphoreHandle_t mtx;
static int depth = 0;

struct Lock {
  Lock() { xSemaphoreTakeRecursive(mtx, portMAX_DELAY); }
  ~Lock() { xSemaphoreGiveRecursive(mtx); }
};

// ── Storage backends: whole queue as text ──────────────────────────────────

static String readAll() {
  if (onSd) {
    File f = SD.open(QFILE, FILE_READ);
    if (!f) return "";
    String s = f.readString();
    f.close();
    return s;
  }
  Preferences p;
  p.begin("kioskq", true);
  String s = p.getString("q", "");
  p.end();
  return s;
}

static bool writeAll(const String& s) {
  if (onSd) {
    // Write a new file then swap it in, so a power cut never leaves half a queue.
    File f = SD.open(QTMP, FILE_WRITE);
    if (!f) return false;
    bool ok = f.print(s) == s.length();
    f.close();
    if (!ok) return false;
    SD.remove(QFILE);
    return SD.rename(QTMP, QFILE);
  }
  if (s.length() > NVS_MAX) return false;
  Preferences p;
  p.begin("kioskq", false);
  bool ok = s.length() == 0 ? (p.remove("q") || true) : p.putString("q", s) == s.length();
  p.end();
  return ok;
}

static int countLines(const String& s) {
  int n = 0;
  for (size_t i = 0; i < s.length(); i++)
    if (s[i] == '\n') n++;
  return n;
}

// ── API ────────────────────────────────────────────────────────────────────

void queueBegin() {
  mtx = xSemaphoreCreateRecursiveMutex();
  sdSpi.begin(PIN_SD_SCK, PIN_SD_MISO, PIN_SD_MOSI, PIN_SD_CS);
  onSd = SD.begin(PIN_SD_CS, sdSpi, 4000000);
  Lock l;
  if (onSd) {
    // Events saved to NVS while the card was out move to the card.
    Preferences p;
    p.begin("kioskq", false);
    String nv = p.getString("q", "");
    if (nv.length()) {
      String all = readAll() + nv;
      if (writeAll(all)) p.remove("q");
    }
    p.end();
  }
  depth = countLines(readAll());
}

bool queueOnSd() { return onSd; }
int queueDepth() { return depth; }

bool queueAppend(const String& line) {
  Lock l;
  if (depth >= QUEUE_MAX_EVENTS) return false;
  if (onSd) {
    File f = SD.open(QFILE, FILE_APPEND);
    if (!f) return false;
    bool ok = f.print(line + "\n") == line.length() + 1;
    f.close();
    if (ok) depth++;
    return ok;
  }
  String all = readAll() + line + "\n";
  if (!writeAll(all)) return false;
  depth++;
  return true;
}

int queuePeek(String* lines, int maxLines) {
  Lock l;
  String all = readAll();
  int n = 0;
  size_t start = 0;
  while (n < maxLines && start < all.length()) {
    int nl = all.indexOf('\n', start);
    if (nl < 0) break;
    if (nl > (int)start) lines[n++] = all.substring(start, nl);
    start = nl + 1;
  }
  return n;
}

static bool lineHasUuid(const String& line, const String& uuid) {
  return line.indexOf("\"uuid\":\"" + uuid + "\"") >= 0;
}

void queueRemoveUuids(const String* uuids, int n) {
  if (n <= 0) return;
  Lock l;
  String all = readAll(), kept;
  size_t start = 0;
  int left = 0;
  while (start < all.length()) {
    int nl = all.indexOf('\n', start);
    if (nl < 0) break;
    String line = all.substring(start, nl);
    start = nl + 1;
    bool drop = false;
    for (int i = 0; i < n && !drop; i++) drop = lineHasUuid(line, uuids[i]);
    if (!drop && line.length()) {
      kept += line + "\n";
      left++;
    }
  }
  if (writeAll(kept)) depth = left;
}

bool queueRemoveUuid(const char* uuid) {
  Lock l;
  int before = depth;
  String u(uuid);
  queueRemoveUuids(&u, 1);
  return depth < before;
}
