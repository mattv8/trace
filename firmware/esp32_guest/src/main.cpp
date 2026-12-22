#include <cstdio>
#include "Arduino.h"
#include "driver/rmt.h"
#include "esp_timer.h"
#include "relay_controller.h"

#ifdef TRACE_TIMER_RMT
extern "C" bool trace_rmt_active(rmt_channel_t id);
#endif

namespace {
void mark(const char* name, bool value) {
  std::printf("TRACE_CHECK %s %d\n", name, value);
  std::fflush(stdout);
}

void pulse(const char* name, rmt_channel_t channel, unsigned duration_ms) {
  const bool accepted = relay::press(name);
  const auto started = esp_timer_get_time();
  mark(name, accepted);
  mark("busy", !relay::press("door") && !relay::inhibit());
#ifdef TRACE_TIMER_RMT
  mark("active", trace_rmt_active(channel));
#endif
  const esp_err_t completed = rmt_wait_tx_done(channel, pdMS_TO_TICKS(duration_ms + 100));
#ifdef TRACE_TIMER_RMT
  mark("idle", !trace_rmt_active(channel));
#endif
  auto elapsed_us = esp_timer_get_time() - started;
  std::printf("TRACE_WAIT %s %d %lld\n", name, int(completed), elapsed_us);
  std::fflush(stdout);
  delay(2050);
}
}

void setup() {
#ifdef TRACE_TIMER_RMT
  std::printf("TRACE_TARGET timed-fake-rmt\n");
#else
  std::printf("TRACE_TARGET native-rmt\n");
#endif
  std::fflush(stdout);
  mark("setup", true);
  if (!relay::begin()) {
    mark("initialized", false);
    return;
  }
  mark("initialized", true);
  mark("boot_inhibited", !relay::ready() && !relay::press("door"));
  relay::resume();  // Isolated controller-level stimulus; no network boot policy is included.
  mark("ready", relay::ready());
  mark("unknown", !relay::press("unknown"));
  delay(1000);
  pulse("door", RMT_CHANNEL_0, 250);
  pulse("light", RMT_CHANNEL_1, 250);
  pulse("lock", RMT_CHANNEL_2, 2200);
  mark("maintenance", relay::inhibit() && !relay::press("door"));
  relay::release();
  mark("released", relay::ready());
  mark("done", true);
}

void loop() { delay(100); }
