// XPT2046 resistive touch, bit-banged (the SD card keeps the VSPI bus), with
// debounce and phantom-touch filtering for a humid room, and a 3x3-grid
// calibration saved in NVS.
#pragma once
#include <Arduino.h>

void touchBegin();                       // pins + saved calibration
bool touchCalibrated();
bool touchRead(int16_t& x, int16_t& y);  // debounced, calibrated screen point
bool touchRawPressed();                  // any valid press right now (boot gesture)
void touchCalibrate();                   // full-screen crosshair routine; saves to NVS
String touchDebug();                     // calibration and last press, for the status page
