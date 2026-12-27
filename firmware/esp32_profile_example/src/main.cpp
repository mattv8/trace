#include <cstdio>
#include "Arduino.h"
#include "driver/rmt.h"
#include "esp_timer.h"

namespace {
constexpr unsigned kDivider = 250;

void mark(const char* name, bool success) {
  std::printf("TRACE_CHECK %s %d\n", name, success);
  std::fflush(stdout);
}

bool configure(gpio_num_t pin, rmt_channel_t channel) {
  rmt_config_t config = RMT_DEFAULT_CONFIG_TX(pin, channel);
  config.clk_div = kDivider;
  config.tx_config.idle_output_en = true;
  config.tx_config.idle_level = RMT_IDLE_LEVEL_LOW;
  config.tx_config.loop_en = false;
  config.tx_config.carrier_en = false;
  return rmt_config(&config) == ESP_OK && rmt_driver_install(channel, 0, 0) == ESP_OK;
}

bool pulse(const char* name, rmt_channel_t channel, unsigned first_ticks, unsigned second_ticks) {
  rmt_item32_t item{};
  item.level0 = 1;
  item.duration0 = first_ticks;
  item.level1 = second_ticks != 0;
  item.duration1 = second_ticks;
  const auto started = esp_timer_get_time();
  const esp_err_t accepted = rmt_write_items(channel, &item, 1, false);
  mark(name, accepted == ESP_OK);
  const esp_err_t completed = accepted == ESP_OK ? rmt_wait_tx_done(channel, pdMS_TO_TICKS(500)) : accepted;
  const auto elapsed = esp_timer_get_time() - started;
  std::printf("TRACE_WAIT %s %d %lld\n", name, int(completed), static_cast<long long>(elapsed));
  std::fflush(stdout);
  return completed == ESP_OK;
}
}

void setup() {
  std::printf("TRACE_TARGET native-rmt\n");
  std::fflush(stdout);
  const bool ready = configure(GPIO_NUM_18, RMT_CHANNEL_2) && configure(GPIO_NUM_19, RMT_CHANNEL_3);
  mark("ready", ready);
  if (!ready) return;
  delay(1000);
  if (!pulse("fan", RMT_CHANNEL_2, 32000, 0)) return;
  delay(100);
  if (!pulse("pump", RMT_CHANNEL_3, 24000, 24000)) return;
  mark("done", true);
}

void loop() { delay(100); }
