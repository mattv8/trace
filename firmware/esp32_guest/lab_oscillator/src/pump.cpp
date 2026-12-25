#include <Arduino.h>
#include <cstdio>

// Emulator diagnostic only: not product firmware or physical hardware evidence.
// Runs a pump while the tank asks for water, and stops for good when no motor current appears.
namespace {
constexpr unsigned long kStartDelayMs = 200;    // Outputs stay off this long after every boot.
constexpr unsigned long kCurrentDeadlineMs = 50;
constexpr unsigned long kPollMs = 1;

enum class State { Waiting, Idle, Starting, Running, Fault };
State state = State::Waiting;
unsigned long entered = 0;

void enter(State next, const char* name) {
  state = next;
  entered = millis();
  digitalWrite(LAB_PUMP_PIN, next == State::Starting || next == State::Running ? HIGH : LOW);
  std::printf("LAB_PUMP %s\n", name);
  std::fflush(stdout);
}

bool elapsed(unsigned long duration) { return millis() - entered >= duration; }
}

void setup() {
  pinMode(LAB_LEVEL_PIN, INPUT);
  pinMode(LAB_CURRENT_PIN, INPUT);
  digitalWrite(LAB_PUMP_PIN, LOW);
  pinMode(LAB_PUMP_PIN, OUTPUT);
  enter(State::Waiting, "WAITING");
}

void loop() {
  const bool wanted = digitalRead(LAB_LEVEL_PIN) == LOW;     // The float switch closes to ground when the tank is low.
  const bool current = digitalRead(LAB_CURRENT_PIN) == HIGH;
  switch (state) {
    case State::Waiting:
      if (elapsed(kStartDelayMs)) enter(State::Idle, "IDLE");
      break;
    case State::Idle:
      if (wanted) enter(State::Starting, "STARTING");
      break;
    case State::Starting:
      if (current) enter(State::Running, "RUNNING");
      else if (elapsed(kCurrentDeadlineMs)) enter(State::Fault, "FAULT NO_CURRENT");
      break;
    case State::Running:
      if (!wanted) enter(State::Idle, "IDLE");
      else if (!current) enter(State::Fault, "FAULT CURRENT_LOST");
      break;
    case State::Fault:
      break;
  }
  delay(kPollMs);
}
