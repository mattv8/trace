#include <Arduino.h>
#include <cstdio>
#include "soc/gpio_struct.h"

// Emulator diagnostic only: not product firmware or physical hardware evidence.
namespace {
constexpr unsigned long kInputTimeoutMs = 10000;
constexpr unsigned long kFeedbackTimeoutMs = 2000;
constexpr unsigned long kInitialSettleMs = 1000;

void marker(const char* message) {
  std::printf("LAB_DIAGNOSTIC %s\n", message);
  std::fflush(stdout);
}

bool inputHigh(unsigned pin) {
  const uint32_t levels = pin < 32 ? GPIO.in : GPIO.in1.data;
  return ((levels >> (pin % 32)) & 1U) != 0;
}

bool waitForInput(unsigned pin, bool high, unsigned long timeout_ms) {
  const unsigned long started = millis();
  while (millis() - started < timeout_ms) {
    if (inputHigh(pin) == high) {
      return true;
    }
    delay(1);
  }
  return false;
}
}

void setup() {
  pinMode(27, INPUT);
  pinMode(32, INPUT);
  pinMode(25, OUTPUT);
  digitalWrite(25, LOW);
  delay(kInitialSettleMs);
  if (inputHigh(27) || inputHigh(32)) {
    marker("FAIL INITIAL_INPUT_HIGH");
    return;
  }
  marker("READY");

  if (!waitForInput(27, true, kInputTimeoutMs)) {
    marker("FAIL INPUT_TIMEOUT");
    return;
  }
  marker("INPUT_HIGH");
  digitalWrite(25, HIGH);
  if (!waitForInput(32, true, kFeedbackTimeoutMs)) {
    digitalWrite(25, LOW);
    marker("FAIL FEEDBACK_TIMEOUT");
    return;
  }
  marker("FEEDBACK_HIGH_READ");
  digitalWrite(25, LOW);
  marker("PASS OUTPUT_LOW");
}

void loop() { delay(100); }
