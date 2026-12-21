// LVGL screens. Everything the kiosk can do to a block comes from the server's
// "actions" list; the kiosk knows no lifecycle states.
#pragma once

void uiBegin();
void uiTick();     // from loop(): network responses, status bar, toasts, refresh
