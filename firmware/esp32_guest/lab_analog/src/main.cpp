#include <Arduino.h>
#include <cstdio>

// Emulator diagnostic only: not product firmware or physical hardware evidence.
namespace {
constexpr uint8_t kSensePin = 34;
constexpr uint8_t kOutputPin = 25;
constexpr uint32_t kThresholdMv = 1500;
constexpr unsigned long kPeriodMs = 100;
}

void setup() {
  pinMode(kOutputPin, OUTPUT);
  digitalWrite(kOutputPin, LOW);
}

void loop() {
  const uint32_t millivolts = analogReadMilliVolts(kSensePin);
  const bool high = millivolts > kThresholdMv;
  digitalWrite(kOutputPin, high ? HIGH : LOW);
  std::printf("LAB_ANALOG %u mV %s\n", static_cast<unsigned>(millivolts), high ? "HIGH" : "LOW");
  std::fflush(stdout);
  delay(kPeriodMs);
}
