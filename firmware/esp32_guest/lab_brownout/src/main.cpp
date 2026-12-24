#include <Arduino.h>
#include <WiFi.h>
#include <cstdio>
#include <cstring>
#include "esp_partition.h"
#include "esp_system.h"
#include "hal/brownout_hal.h"
#include "soc/rtc_cntl_struct.h"

// Emulator diagnostic only: not product firmware or physical hardware evidence.
namespace {
constexpr uint8_t kHeartbeatPin = 4;   // Toggles while the loop runs.
constexpr uint8_t kWritingPin = 16;    // High while the flash is erased, written and read back.
constexpr uint8_t kHeardPin = 17;      // High while the last scan heard an access point.

// Read once at every start; an input that the scenario leaves alone is low.
constexpr uint8_t kLevelPins[] = {18, 19, 21};  // Threshold code of the detector, bit 0 first.
constexpr uint8_t kOwnResetPin = 22;   // High: the detector resets the chip itself, without an interrupt.
constexpr uint8_t kPollPin = 13;       // High: no reset and no interrupt; the loop reads the detector.
constexpr uint8_t kRadioPin = 14;      // High: scan for access points, again and again.

constexpr uint8_t kWritePin = 23;      // A rising edge asks for one flash write.

constexpr unsigned long kHeartbeatMs = 10;
constexpr uint8_t kScanChannel = 1;
constexpr uint32_t kScanMs = 250;      // Two beacons of the emulated access point, 102.4 ms apart.
constexpr uint32_t kPattern = 0x5aa5c33c;

RTC_NOINIT_ATTR uint32_t starts;

struct Settings {
  uint8_t level;
  bool own_reset;
  bool polls;
  bool scans;
};
Settings settings;

template <typename... Values>
void report(const char* format, Values... values) {
  std::printf("LAB_BROWNOUT ");
  std::printf(format, values...);
  std::printf("\n");
  std::fflush(stdout);
}

const char* resetReason() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "POWERON";
    case ESP_RST_SW: return "SOFTWARE";
    case ESP_RST_BROWNOUT: return "BROWNOUT";
    case ESP_RST_PANIC: return "PANIC";
    case ESP_RST_INT_WDT: return "INTERRUPT_WATCHDOG";
    case ESP_RST_TASK_WDT: return "TASK_WATCHDOG";
    case ESP_RST_WDT: return "WATCHDOG";
    default: return "OTHER";
  }
}

Settings readSettings() {
  uint8_t level = 0;
  for (size_t bit = 0; bit < sizeof(kLevelPins); ++bit) {
    pinMode(kLevelPins[bit], INPUT_PULLDOWN);
    level |= digitalRead(kLevelPins[bit]) << bit;
  }
  for (const uint8_t pin : {kOwnResetPin, kPollPin, kRadioPin, kWritePin}) pinMode(pin, INPUT_PULLDOWN);
  return {level, digitalRead(kOwnResetPin) == HIGH, digitalRead(kPollPin) == HIGH, digitalRead(kRadioPin) == HIGH};
}

// ESP-IDF has enabled the detector at its default level, with its own interrupt handler.
void setUpDetector() {
  if (settings.own_reset || settings.polls) brownout_hal_intr_enable(false);
  const brownout_hal_config_t config = {
      .threshold = settings.level,
      .enabled = true,
      .reset_enabled = settings.own_reset,
      .flash_power_down = true,
      .rf_power_down = true,
  };
  brownout_hal_config(&config);
}

void scan() {
  const int16_t heard = WiFi.scanComplete();
  if (heard == WIFI_SCAN_RUNNING) return;
  if (heard >= 0) digitalWrite(kHeardPin, heard > 0);
  constexpr bool kInBackground = true, kHidden = true, kPassive = true;
  WiFi.scanNetworks(kInBackground, kHidden, kPassive, kScanMs, kScanChannel);
}

const esp_partition_t* storage() {
  return esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_SPIFFS, nullptr);
}

bool writeFlash(const esp_partition_t* partition) {
  uint32_t page[SPI_FLASH_SEC_SIZE / 16 / sizeof(uint32_t)];
  for (size_t i = 0; i < sizeof(page) / sizeof(*page); ++i) page[i] = kPattern + i;
  uint32_t stored[sizeof(page) / sizeof(*page)];
  return esp_partition_erase_range(partition, 0, SPI_FLASH_SEC_SIZE) == ESP_OK &&
         esp_partition_write(partition, 0, page, sizeof(page)) == ESP_OK &&
         esp_partition_read(partition, 0, stored, sizeof(stored)) == ESP_OK &&
         std::memcmp(page, stored, sizeof(page)) == 0;
}

void serveWriteRequest() {
  static bool requested = false;
  const bool request = digitalRead(kWritePin) == HIGH;
  if (request && !requested) {
    digitalWrite(kWritingPin, HIGH);
    const bool stored = writeFlash(storage());
    digitalWrite(kWritingPin, LOW);
    report("WRITE %s", stored ? "OK" : "FAILED");
  }
  requested = request;
}

void reportDetector() {
  static bool reported = false;
  const bool detected = RTCCNTL.brown_out.det;
  if (detected != reported) report("DETECTED %d", detected);
  reported = detected;
}
}

void setup() {
  for (const uint8_t pin : {kHeartbeatPin, kWritingPin, kHeardPin}) {
    digitalWrite(pin, LOW);
    pinMode(pin, OUTPUT);
  }
  if (esp_reset_reason() == ESP_RST_POWERON) starts = 0;
  report("START %u reason=%s", static_cast<unsigned>(++starts), resetReason());
  settings = readSettings();
  if (settings.scans) WiFi.mode(WIFI_MODE_STA);
  setUpDetector();
  report("READY level=%u %s", settings.level,
         settings.own_reset ? "own-reset" : settings.polls ? "polling" : "interrupt");
}

void loop() {
  static bool high = false;
  high = !high;
  digitalWrite(kHeartbeatPin, high);
  serveWriteRequest();
  if (settings.polls) reportDetector();
  if (settings.scans) scan();
  delay(kHeartbeatMs);
}
