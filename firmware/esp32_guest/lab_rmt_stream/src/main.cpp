#include <Arduino.h>
#include <cstdio>
#include "driver/rmt.h"
#include "esp_intr_alloc.h"
#include "soc/rmt_struct.h"

// Emulator diagnostic only: not product firmware or physical hardware evidence.
// The frames are specified in README.md; run.py calculates them on the host.
namespace {
constexpr rmt_channel_t kStripChannel = RMT_CHANNEL_3;
constexpr gpio_num_t kStripPin = GPIO_NUM_18;
constexpr uint8_t kStripDivider = 2;  // 25 ns ticks
constexpr rmt_channel_t kRemoteChannel = RMT_CHANNEL_4;
constexpr gpio_num_t kRemotePin = GPIO_NUM_19;
constexpr uint8_t kRemoteDivider = 80;  // 1 us ticks

constexpr rmt_item32_t kZeroBit = {{{16, 1, 34, 0}}};
constexpr rmt_item32_t kOneBit = {{{32, 1, 18, 0}}};
constexpr size_t kStripBytes = 60;
constexpr int kRampLengths[] = {63, 64, 65, 96, 128, 200};
constexpr int kLongestRamp = 200;
constexpr int kMessages = 3;
constexpr int kMessageItems = 34;
constexpr int kRemoteItems = kMessages * kMessageItems;
constexpr TickType_t kEndTimeout = pdMS_TO_TICKS(1000);

uint8_t strip_bytes[kStripBytes];
rmt_item32_t ramp_items[kLongestRamp];
rmt_item32_t remote_items[kRemoteItems];

intr_handler_t driver_handler;
volatile uint32_t interrupts;

void IRAM_ATTR countInterrupt(void* arg) {
  interrupts = interrupts + 1;
  driver_handler(arg);
}

// The driver calls this for the first block, then from its interrupt handler at every refill.
void IRAM_ATTR bytesToItems(const void* source, rmt_item32_t* items, size_t size, size_t wanted,
                            size_t* translated, size_t* count) {
  const auto* bytes = static_cast<const uint8_t*>(source);
  size_t used = 0;
  size_t written = 0;
  while (used < size && written < wanted) {
    for (int bit = 7; bit >= 0; --bit) {
      items[written++].val = (bytes[used] >> bit) & 1 ? kOneBit.val : kZeroBit.val;
    }
    ++used;
  }
  *translated = used;
  *count = written;
}

void buildFrames() {
  for (size_t i = 0; i < kStripBytes; ++i) {
    strip_bytes[i] = static_cast<uint8_t>(37 * i + 11);
  }
  for (uint32_t i = 0; i < kLongestRamp; ++i) {
    ramp_items[i] = {{{40 + i, 1, 240 - i, 0}}};
  }
  // An infrared receiver's output: idle high, a mark is low.
  auto* item = remote_items;
  for (uint32_t message = 0; message < kMessages; ++message) {
    const uint32_t code = 0x10EF8877U ^ (message * 0x01010101U);
    *item++ = {{{9000, 0, 4500, 1}}};
    for (int bit = 0; bit < 32; ++bit) {
      *item++ = {{{560, 0, (code >> bit) & 1 ? 1690U : 560U, 1}}};
    }
    *item++ = {{{560, 0, 20000, 1}}};
  }
}

bool configure(rmt_channel_t channel, gpio_num_t pin, uint8_t divider, rmt_idle_level_t idle) {
  rmt_config_t config = RMT_DEFAULT_CONFIG_TX(pin, channel);
  config.clk_div = divider;
  config.tx_config.idle_level = idle;
  return rmt_config(&config) == ESP_OK && rmt_driver_install(channel, 0, 0) == ESP_OK;
}

void report(const char* frame, int items, esp_err_t result) {
  std::printf("LAB_RMT_STREAM %s %d %d %u\n", frame, items, static_cast<int>(result),
              static_cast<unsigned>(interrupts));
  std::fflush(stdout);
  interrupts = 0;
  delay(1);
}

esp_err_t sendItems(rmt_channel_t channel, const rmt_item32_t* items, int count) {
  const esp_err_t accepted = rmt_write_items(channel, items, count, false);
  return accepted == ESP_OK ? rmt_wait_tx_done(channel, kEndTimeout) : accepted;
}

#ifdef LAB_RMT_STREAM_NEGATIVE
// The stop word of a short frame is replaced while the first item goes out, so the
// transmitter runs on into memory that nobody has written.
void sendPastStopWord() {
  constexpr int kShortFrame = 8;
  rmt_write_items(kRemoteChannel, remote_items, kShortFrame, false);
  delay(2);
  RMTMEM.chan[kRemoteChannel].data32[kShortFrame].val = remote_items[kShortFrame].val;
  report("past-stop-word", kShortFrame, rmt_wait_tx_done(kRemoteChannel, pdMS_TO_TICKS(100)));
}

// The interrupt is held off for longer than a block lasts, so the refill comes too late.
void sendWithLateRefill() {
  rmt_write_items(kStripChannel, ramp_items, kLongestRamp, false);
  portDISABLE_INTERRUPTS();
  ets_delay_us(600);
  portENABLE_INTERRUPTS();
  report("late-refill", kLongestRamp, rmt_wait_tx_done(kStripChannel, kEndTimeout));
}

// The driver's stop in the middle of a frame. The item being sent is completed, one more may
// follow, and the frame after it goes out whole.
void stopInFrame() {
  rmt_write_items(kStripChannel, ramp_items, kLongestRamp, false);
  delayMicroseconds(700);
  rmt_tx_stop(kStripChannel);
  report("stopped", kLongestRamp, rmt_wait_tx_done(kStripChannel, kEndTimeout));
  report("after-stop", kRampLengths[0], sendItems(kStripChannel, ramp_items, kRampLengths[0]));
}

void sendFrames() {
  sendPastStopWord();
  sendWithLateRefill();
  stopInFrame();
}
#else
esp_err_t sendStrip() {
  const esp_err_t accepted = rmt_write_sample(kStripChannel, strip_bytes, kStripBytes, false);
  return accepted == ESP_OK ? rmt_wait_tx_done(kStripChannel, kEndTimeout) : accepted;
}

void sendFrames() {
  report("strip", 8 * kStripBytes, sendStrip());
  for (const int length : kRampLengths) {
    report("ramp", length, sendItems(kStripChannel, ramp_items, length));
  }
  report("remote", kRemoteItems, sendItems(kRemoteChannel, remote_items, kRemoteItems));

  // Both channels at once. The strip starts just before the first refill of the remote frame,
  // which comes 66.3 ms after its start, so the shared interrupt refills both blocks in turn.
  esp_err_t result = rmt_write_items(kRemoteChannel, remote_items, kRemoteItems, false);
  delay(66);
  if (result == ESP_OK) result = sendStrip();
  if (result == ESP_OK) result = sendItems(kStripChannel, ramp_items, kLongestRamp);
  if (result == ESP_OK) result = rmt_wait_tx_done(kRemoteChannel, kEndTimeout);
  report("both", 8 * kStripBytes + kLongestRamp + kRemoteItems, result);
}
#endif
}  // namespace

// The driver is linked unchanged; only the handler it registers is wrapped, to count its calls.
extern "C" esp_err_t __real_esp_intr_alloc(int source, int flags, intr_handler_t handler, void* arg,
                                           intr_handle_t* handle);
extern "C" esp_err_t __wrap_esp_intr_alloc(int source, int flags, intr_handler_t handler, void* arg,
                                           intr_handle_t* handle) {
  if (source == ETS_RMT_INTR_SOURCE) {
    driver_handler = handler;
    handler = countInterrupt;
  }
  return __real_esp_intr_alloc(source, flags, handler, arg, handle);
}

void setup() {
  buildFrames();
  if (!configure(kStripChannel, kStripPin, kStripDivider, RMT_IDLE_LEVEL_LOW) ||
      !configure(kRemoteChannel, kRemotePin, kRemoteDivider, RMT_IDLE_LEVEL_HIGH) ||
      rmt_translator_init(kStripChannel, bytesToItems) != ESP_OK) {
    std::printf("LAB_RMT_STREAM FAIL SETUP\n");
    return;
  }
  sendFrames();
  std::printf("LAB_RMT_STREAM DONE\n");
}

void loop() { delay(100); }
