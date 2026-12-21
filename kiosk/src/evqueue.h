// Offline event queue: one JSON object per line, oldest first. SD card when one
// is inserted, else NVS (holds fewer events). Every write goes through the queue,
// so online and offline taps take the same path. Thread-safe (UI + net task).
#pragma once
#include <Arduino.h>

void   queueBegin();
bool   queueOnSd();
int    queueDepth();
bool   queueAppend(const String& line);          // false when full
int    queuePeek(String* lines, int maxLines);   // oldest first, returns count
bool   queueRemoveUuid(const char* uuid);        // true if it was queued
void   queueRemoveUuids(const String* uuids, int n);
