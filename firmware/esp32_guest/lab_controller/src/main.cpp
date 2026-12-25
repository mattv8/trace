#include <Arduino.h>
#include <cstdio>
#include "boot_health.h"
#include "control/relay_controller.h"
#include "rom/rtc.h"

// Emulator fixture around the unmodified garage controller sources, not product firmware or hardware evidence.
// relay_controller and boot_health decide everything about the relays. A rising edge on GPIO34 stands in for an
// accepted MQTT command, and the network counts as up.
namespace {
constexpr uint8_t kDoorRequestPin = 34;
bool relayInitialized = false;
bool bootReleased = false;
unsigned long bootStarted = 0;
int previousRequest = HIGH;  // A request that is already there at boot is not a new one.

void checkBootHealth() {
  if (bootReleased) return;
  boot_health::Inputs inputs{};
  inputs.elapsedMs = millis() - bootStarted;
  inputs.relayInitialized = relayInitialized;
  inputs.wifiConnected = true;
  if (boot_health::decide(inputs) != boot_health::Decision::Release) return;
  relay::resume();
  bootReleased = true;
  std::printf("LAB_CONTROLLER READY\n");
}
}

void setup() {
  relayInitialized = relay::begin();
  bootStarted = millis();
  pinMode(kDoorRequestPin, INPUT);
  std::printf("LAB_CONTROLLER BOOT %d %d\n", int(rtc_get_reset_reason(0)), relayInitialized);
  enableLoopWDT();
}

void loop() {
  checkBootHealth();
  const int request = digitalRead(kDoorRequestPin);
  if (request == HIGH && previousRequest == LOW) {
    std::printf("LAB_CONTROLLER PRESS %d\n", relay::press("door"));
  }
  previousRequest = request;
  delay(1);
}
