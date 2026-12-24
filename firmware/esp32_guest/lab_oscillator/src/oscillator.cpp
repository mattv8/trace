#include <Arduino.h>

// Emulator diagnostic only: not product firmware or physical hardware evidence.
// The output is always the opposite of the input, so a delay between the two pins sets the period.
namespace {
constexpr unsigned int kDebounceUs = 100;  // A new level of the input counts once it has lasted this long.
int driven = LOW;

int opposite() { return digitalRead(LAB_INPUT_PIN) == LOW ? HIGH : LOW; }
}

void setup() {
  pinMode(LAB_INPUT_PIN, INPUT);
  digitalWrite(LAB_OUTPUT_PIN, driven);
  pinMode(LAB_OUTPUT_PIN, OUTPUT);
}

void loop() {
  const int wanted = opposite();
  if (wanted == driven) return;  // The pin tap records every write, so write only a change.
  delayMicroseconds(kDebounceUs);
  if (opposite() != wanted) return;
  driven = wanted;
  digitalWrite(LAB_OUTPUT_PIN, driven);
}
