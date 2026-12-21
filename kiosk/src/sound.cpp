#include "sound.h"
#include "config.h"

static const int CH = 6;                 // LEDC channel (7 is the backlight)
struct Note { uint16_t hz; uint16_t ms; };
static const Note* seq = nullptr;
static int seqLen = 0, seqPos = 0;
static uint32_t noteEnd = 0;

static const Note OK_NOTES[] = {{1800, 60}, {0, 30}, {2600, 90}};
static const Note QUEUED_NOTES[] = {{1800, 80}};
static const Note ERR_NOTES[] = {{400, 220}, {0, 60}, {300, 300}};

void soundBegin() {
  ledcAttachChannel(PIN_SPEAKER, 2000, 8, CH);
  ledcWriteTone(PIN_SPEAKER, 0);
}

static void play(const Note* n, int len) {
  seq = n;
  seqLen = len;
  seqPos = 0;
  noteEnd = 0;
}

void soundTick() {
  if (!seq) return;
  if (millis() < noteEnd) return;
  if (seqPos >= seqLen) {
    ledcWriteTone(PIN_SPEAKER, 0);
    seq = nullptr;
    return;
  }
  ledcWriteTone(PIN_SPEAKER, seq[seqPos].hz);
  noteEnd = millis() + seq[seqPos].ms;
  seqPos++;
}

void chirpOk() { play(OK_NOTES, 3); }
void chirpQueued() { play(QUEUED_NOTES, 1); }
void toneError() { play(ERR_NOTES, 3); }
