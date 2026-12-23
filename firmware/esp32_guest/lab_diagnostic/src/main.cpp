#include <Arduino.h>
#include <cstdio>
#include "soc/gpio_reg.h"
#include "soc/gpio_sig_map.h"
#include "soc/gpio_struct.h"
#include "soc/io_mux_reg.h"
#include "soc/rtc_io_reg.h"

// Emulator diagnostic only: not product firmware or physical hardware evidence.
namespace {
constexpr unsigned long kInputTimeoutMs = 10000;
constexpr unsigned long kFeedbackTimeoutMs = 2000;
constexpr unsigned long kInitialSettleMs = 1000;

void marker(const char* message) {
  std::printf("LAB_DIAGNOSTIC %s\n", message);
  std::fflush(stdout);
}

bool inputHigh(unsigned pin) {
  const uint32_t levels = pin < 32 ? GPIO.in : GPIO.in1.data;
  return ((levels >> (pin % 32)) & 1U) != 0;
}

bool waitForInput(unsigned pin, bool high, unsigned long timeout_ms) {
  const unsigned long started = millis();
  while (millis() - started < timeout_ms) {
    if (inputHigh(pin) == high) {
      return true;
    }
    delay(1);
  }
  return false;
}
}

void setup() {
  // TOUCH_PAD7 RDE has a disputed reset value in the emulator model.
  REG_SET_BIT(RTC_IO_TOUCH_PAD7_REG, RTC_IO_TOUCH_PAD7_RDE);
  REG_CLR_BIT(RTC_IO_TOUCH_PAD7_REG, RTC_IO_TOUCH_PAD7_RDE);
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
  REG_WRITE(GPIO_ENABLE_W1TS_REG, BIT(25));
  delay(kInitialSettleMs);
  if (inputHigh(27) || inputHigh(32)) {
    marker("FAIL INITIAL_INPUT_HIGH");
    return;
  }
  marker("READY");

  if (!waitForInput(27, true, kInputTimeoutMs)) {
    marker("FAIL INPUT_TIMEOUT");
    return;
  }
  marker("INPUT_HIGH");
  digitalWrite(25, HIGH);
  if (!waitForInput(32, true, kFeedbackTimeoutMs)) {
    digitalWrite(25, LOW);
    marker("FAIL FEEDBACK_TIMEOUT");
    return;
  }
  marker("FEEDBACK_HIGH_READ");
  digitalWrite(25, LOW);
  marker("PASS OUTPUT_LOW");
}

void loop() { delay(100); }
