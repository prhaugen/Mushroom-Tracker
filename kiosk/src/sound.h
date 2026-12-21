// Non-blocking speaker tones on the CYD speaker connector (GPIO26).
#pragma once
#include <Arduino.h>

void soundBegin();
void soundTick();          // call from loop()
void chirpOk();            // saved on the server
void chirpQueued();        // saved on the kiosk, will send later
void toneError();          // rejected or failed
