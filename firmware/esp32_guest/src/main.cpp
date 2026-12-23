#include <cstdio>
#include "Arduino.h"
#include "driver/rmt.h"
#include "esp_timer.h"
#include "relay_controller.h"
#include "rom/rtc.h"
#include "soc/gpio_reg.h"
#include "soc/gpio_sig_map.h"
#include "soc/io_mux_reg.h"
#include "soc/rtc_io_reg.h"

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
  // Fixture-only setup, not product firmware. RDE is disputed at power-on;
  // a digital reboot retains it and must not introduce a new pull transient.
  if (rtc_get_reset_reason(0) == POWERON_RESET) {
    REG_SET_BIT(RTC_IO_TOUCH_PAD7_REG, RTC_IO_TOUCH_PAD7_RDE);
    REG_CLR_BIT(RTC_IO_TOUCH_PAD7_REG, RTC_IO_TOUCH_PAD7_RDE);
  }
#ifndef TRACE_TIMER_RMT
  REG_WRITE(GPIO_ENABLE_W1TC_REG, BIT(25) | BIT(27));
  REG_WRITE(GPIO_ENABLE1_W1TC_REG, BIT(0));
  REG_WRITE(GPIO_OUT_W1TC_REG, BIT(25) | BIT(27));
  REG_WRITE(GPIO_OUT1_W1TC_REG, BIT(0));
  REG_WRITE(GPIO_FUNC25_OUT_SEL_CFG_REG, SIG_GPIO_OUT_IDX | GPIO_FUNC25_OEN_SEL);
  REG_WRITE(GPIO_FUNC27_OUT_SEL_CFG_REG, SIG_GPIO_OUT_IDX | GPIO_FUNC27_OEN_SEL);
  REG_WRITE(GPIO_FUNC32_OUT_SEL_CFG_REG, SIG_GPIO_OUT_IDX | GPIO_FUNC32_OEN_SEL);
  constexpr uint32_t kGpioInput = (2U << MCU_SEL_S) | FUN_IE | (2U << FUN_DRV_S);
  REG_WRITE(IO_MUX_GPIO25_REG, kGpioInput);
  REG_WRITE(IO_MUX_GPIO27_REG, kGpioInput);
  REG_WRITE(IO_MUX_GPIO32_REG, kGpioInput);
  REG_CLR_BIT(GPIO_PIN25_REG, GPIO_PIN25_PAD_DRIVER);
#endif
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
