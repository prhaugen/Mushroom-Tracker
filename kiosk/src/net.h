// Wi-Fi, NTP, the kiosk API client and the network task (core 0). The UI never
// waits on the network: it posts requests and polls for responses.
#pragma once
#include <Arduino.h>
#include <HTTPClient.h>
#include <WiFi.h>

enum ReqType : uint8_t { REQ_HOME, REQ_BATCHES, REQ_DETAIL, REQ_FLUSH, REQ_UNDO, REQ_OTA };
enum RespType : uint8_t {
  RESP_HOME, RESP_BATCHES, RESP_DETAIL,   // body = JSON from the server
  RESP_RESULTS,                           // body = {"results":[...]} after a flush
  RESP_QUEUED,                            // flush failed: events stay queued
  RESP_UNDO,                              // body = server reply, http = status
  RESP_FAIL                               // a GET failed (http < 0: no connection)
};

struct NetResp {
  RespType type;
  int id;            // batch id for RESP_DETAIL
  int http;          // HTTP status, or < 0 for no connection
  char uuid[37];     // RESP_UNDO
  char* body;        // malloc'd; the receiver frees it
};

void netBegin();
void netRequest(ReqType t, int id = 0, const char* uuid = nullptr);
bool netPoll(NetResp& r);

bool     netWifiUp();
int      netRssi();
bool     netServerOk();          // last request reached the server
time_t   netLastSync();          // last successful 200 from the server (0 = never)
bool     netTimeSynced();
uint32_t netBootCount();
String   netHostname();
String   netIp();
String   netBaseUrl();           // resolved server URL, "" until known
String   isoUtcNow();            // "2026-12-21T14:05:00Z"
String   newUuid();
int      netHttpGetStream(const String& path, HTTPClient& http, WiFiClient& client);
