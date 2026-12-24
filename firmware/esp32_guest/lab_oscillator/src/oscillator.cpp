#include <Arduino.h>

// Emulator diagnostic only: not product firmware or physical hardware evidence.
// The output is always the opposite of the input, so a delay between the two pins sets the period.
namespace {
int driven = LOW;
}

void setup() {
  pinMode(LAB_INPUT_PIN, INPUT);
  digitalWrite(LAB_OUTPUT_PIN, driven);
  pinMode(LAB_OUTPUT_PIN, OUTPUT);
}

void loop() {
  const int wanted = digitalRead(LAB_INPUT_PIN) == LOW ? HIGH : LOW;
  if (wanted == driven) return;  // The pin tap records every write, so write only a change.
  driven = wanted;
  digitalWrite(LAB_OUTPUT_PIN, driven);
}
