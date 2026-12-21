#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#include "driver/rmt.h"
#include "freertos/semphr.h"
#include "relay_controller.h"

static int64_t time_us = 0;
static rmt_config_t configs[3]{};
static uint64_t high_ticks[3]{};
static int writes[3]{};
static int levels[40]{};
static int directions[40]{};

int gpio_set_level(int pin, int level) { levels[pin] = level; return ESP_OK; }
int gpio_set_direction(int pin, int direction) { directions[pin] = direction; return ESP_OK; }
int rmt_config(const rmt_config_t* c) { configs[c->channel] = *c; return ESP_OK; }
int rmt_driver_install(int, int, int) { return ESP_OK; }
int rmt_wait_tx_done(int, int) { return ESP_OK; }
int rmt_tx_stop(int) { return ESP_OK; }
int64_t esp_timer_get_time() { return time_us; }
SemaphoreHandle_t xSemaphoreCreateMutex() { static int mutex; return &mutex; }
int xSemaphoreTake(SemaphoreHandle_t, int) { return 1; }
int xSemaphoreGive(SemaphoreHandle_t) { return 1; }
int rmt_write_items(int channel, const rmt_item32_t* items, int count, bool wait) {
  assert(!wait && count > 0);
  uint64_t ticks = 0;
  for (int i = 0; i < count; ++i) {
    const bool last = i == count - 1;
    if (!items[i].level0 || !items[i].duration0 ||
        (!last && (!items[i].level1 || !items[i].duration1))) {
      std::cerr << "invalid RMT waveform: expected contiguous high followed by terminator\n";
      std::abort();
    }
    ticks += items[i].duration0;
    if (items[i].level1) ticks += items[i].duration1;
  }
  ++writes[channel];
  high_ticks[channel] += ticks;
  return ESP_OK;
}

int main() {
  assert(!relay::press("door"));
  assert(relay::begin());
  assert(!relay::begin());
  assert(!relay::ready());
  assert(!relay::press("door"));
  relay::resume();
  assert(relay::ready());
  assert(!relay::press("invalid"));
  assert(relay::press("door"));
  assert(!relay::press("light"));
  assert(!relay::inhibit());
  time_us = 3000000;
  assert(relay::inhibit());
  assert(!relay::press("light"));
  relay::release();
  assert(relay::press("light"));
  time_us = 6000000;
  assert(relay::press("lock"));
  const char* names[] = {"door", "light", "lock"};
  std::cout << "{";
  for (int i = 0; i < 3; ++i) {
    assert(writes[i] == 1 && configs[i].clk_div == 250);
    assert(configs[i].tx_config.idle_output_en && configs[i].tx_config.idle_level == 0);
    assert(directions[configs[i].gpio_num] == GPIO_MODE_OUTPUT && levels[configs[i].gpio_num] == 0);
    if (i) std::cout << ",";
    std::cout << "\"" << names[i] << "\":{\"pin\":" << configs[i].gpio_num
              << ",\"high_ticks\":" << high_ticks[i]
              << ",\"ticks_per_ms\":320}";
  }
  std::cout << "}\n";
}
