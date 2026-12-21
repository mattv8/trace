#pragma once
#include <cstdint>
#include "gpio.h"
using rmt_channel_t = int;
constexpr int ESP_OK = 0, RMT_CHANNEL_0 = 0, RMT_CHANNEL_1 = 1, RMT_CHANNEL_2 = 2;
constexpr int RMT_MODE_TX = 0, RMT_IDLE_LEVEL_LOW = 0;
struct rmt_config_t {
  int rmt_mode, channel, gpio_num, clk_div, mem_block_num;
  struct { bool idle_output_en; int idle_level; } tx_config;
};
union rmt_item32_t {
  uint32_t val;
  struct { uint32_t duration0 : 15, level0 : 1, duration1 : 15, level1 : 1; };
};
int rmt_config(const rmt_config_t*);
int rmt_driver_install(int, int, int);
int rmt_wait_tx_done(int, int);
int rmt_write_items(int, const rmt_item32_t*, int, bool);
int rmt_tx_stop(int);
