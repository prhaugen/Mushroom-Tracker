// Pull OTA from /api/kiosk/firmware with SHA-256 check and automatic rollback.
#pragma once
#include <Arduino.h>

void   otaBootCheck();        // early in setup(): count tries of a new image, roll back a boot loop
void   otaHealthTick();       // from loop(): mark a new image good, or roll it back after 60 s
bool   otaCheck();            // network task: check, download, verify, flash, reboot
String otaStatus();           // one line for Settings / the status page
