#include <atomic>
#include <cinttypes>
#include <cstdio>
#include "Arduino.h"
#include "driver/rmt.h"
#include "esp_timer.h"
#include "freertos/semphr.h"

namespace {
struct Channel {
  rmt_config_t config{};
  esp_timer_handle_t timer{};
  SemaphoreHandle_t completion{};
  std::atomic<bool> high{false};
  uint32_t high_ticks{};
  uint32_t low_ticks{};
  uint64_t scheduled_us{};
  int64_t started_us{};
};
Channel channels[RMT_CHANNEL_MAX];

Channel* channel_for(rmt_channel_t channel) {
  return unsigned(channel) < RMT_CHANNEL_MAX ? &channels[channel] : nullptr;
}

void fall(void* context) {
  auto& channel = *static_cast<Channel*>(context);
  const auto elapsed = esp_timer_get_time() - channel.started_us;
  channel.high.store(false);
  std::printf("TRACE_PULSE %u %u %u %" PRIu32 " %" PRIu32 " %" PRIu64 " %" PRId64 "\n",
              unsigned(channel.config.gpio_num), unsigned(channel.config.channel), unsigned(channel.config.clk_div),
              channel.high_ticks, channel.low_ticks, channel.scheduled_us, elapsed);
  std::fflush(stdout);
  xSemaphoreGive(channel.completion);
}

bool decode(const rmt_item32_t* items, int count, Channel& channel) {
  channel.high_ticks = 0;
  channel.low_ticks = 0;
  for (int i = 0; i < count; ++i) {
    const unsigned levels[] = {items[i].level0, items[i].level1};
    const unsigned durations[] = {items[i].duration0, items[i].duration1};
    for (unsigned j = 0; j < 2; ++j) {
      if (!durations[j] || (levels[j] && channel.low_ticks)) return false;
      (levels[j] ? channel.high_ticks : channel.low_ticks) += durations[j];
    }
  }
  return channel.high_ticks > 0;
}
}

extern "C" bool trace_rmt_active(rmt_channel_t id) {
  const auto* channel = channel_for(id);
  return channel && channel->high.load();
}

extern "C" esp_err_t __wrap_rmt_config(const rmt_config_t* config) {
  auto* channel = config ? channel_for(config->channel) : nullptr;
  if (!channel || config->rmt_mode != RMT_MODE_TX || config->clk_div == 0 ||
      !config->tx_config.idle_output_en || config->tx_config.idle_level != RMT_IDLE_LEVEL_LOW ||
      config->tx_config.loop_en || config->tx_config.carrier_en || config->flags != 0) return ESP_ERR_INVALID_ARG;
  channel->config = *config;
  return ESP_OK;
}

extern "C" esp_err_t __wrap_rmt_driver_install(rmt_channel_t id, size_t rx_size, int interrupt_flags) {
  auto* channel = channel_for(id);
  if (!channel || !channel->config.clk_div || rx_size || interrupt_flags) return ESP_ERR_INVALID_ARG;
  channel->completion = xSemaphoreCreateBinary();
  if (!channel->completion) return ESP_ERR_NO_MEM;
  esp_timer_create_args_t args{};
  args.callback = fall;
  args.arg = channel;
  args.name = "trace-rmt";
  return esp_timer_create(&args, &channel->timer);
}

extern "C" esp_err_t __wrap_rmt_wait_tx_done(rmt_channel_t id, TickType_t ticks) {
  const auto* channel = channel_for(id);
  if (!channel || !channel->timer) return ESP_ERR_INVALID_ARG;
  if (!channel->high.load()) return ESP_OK;
  return xSemaphoreTake(channel->completion, ticks) == pdTRUE ? ESP_OK : ESP_ERR_TIMEOUT;
}

extern "C" esp_err_t __wrap_rmt_write_items(rmt_channel_t id, const rmt_item32_t* items, int count, bool wait) {
  auto* channel = channel_for(id);
  if (!channel || !channel->timer || !items || count <= 0 || count > 64 || wait || channel->high.load()) {
    return ESP_ERR_INVALID_ARG;
  }
  if (!decode(items, count, *channel)) return ESP_ERR_INVALID_ARG;
  const uint32_t apb_hz = getApbFrequency();
  if (apb_hz != 80000000) return ESP_ERR_INVALID_STATE;
  channel->scheduled_us = (uint64_t(channel->high_ticks) * channel->config.clk_div * 1000000 + apb_hz - 1) / apb_hz;
  xSemaphoreTake(channel->completion, 0);
  channel->started_us = esp_timer_get_time();
  channel->high.store(true);
  const auto code = esp_timer_start_once(channel->timer, channel->scheduled_us);
  if (code != ESP_OK) channel->high.store(false);
  return code;
}

extern "C" esp_err_t __wrap_rmt_tx_stop(rmt_channel_t id) {
  auto* channel = channel_for(id);
  if (!channel || !channel->timer) return ESP_ERR_INVALID_ARG;
  esp_timer_stop(channel->timer);
  channel->high.store(false);
  xSemaphoreGive(channel->completion);
  return ESP_OK;
}
