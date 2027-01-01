#include <stdio.h>

#include "driver/gpio.h"
#include "esp_err.h"
#include "esp_rom_uart.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const gpio_num_t input_pin = GPIO_NUM_2;
static const gpio_num_t output_pin = GPIO_NUM_3;
static const int64_t reset_armed_after_us = 11000000;

static void marker(const char *message)
{
    puts(message);
    fflush(stdout);
}

static void release_and_restart(void)
{
    ESP_ERROR_CHECK(gpio_set_direction(output_pin, GPIO_MODE_DISABLE));
    marker("C6 GPIO3 RELEASED");
    vTaskDelay(pdMS_TO_TICKS(500));
    marker("C6 SOFTWARE RESET");
    esp_rom_output_tx_wait_idle(0);
    esp_restart();
}

void app_main(void)
{
    const gpio_config_t input = {
        .pin_bit_mask = 1ULL << input_pin,
        .mode = GPIO_MODE_INPUT,
    };
    const gpio_config_t output = {
        .pin_bit_mask = 1ULL << output_pin,
        .mode = GPIO_MODE_OUTPUT,
    };
    ESP_ERROR_CHECK(gpio_config(&input));
    ESP_ERROR_CHECK(gpio_set_level(output_pin, 0));
    ESP_ERROR_CHECK(gpio_config(&output));
    marker("C6 APP READY");

    const int64_t started_us = esp_timer_get_time();
    int output_level = 0;
    for (;;) {
        const int input_level = gpio_get_level(input_pin);
        if (input_level != output_level) {
            ESP_ERROR_CHECK(gpio_set_level(output_pin, input_level));
            output_level = input_level;
            marker(output_level ? "C6 GPIO3 HIGH" : "C6 GPIO3 LOW");
        }
        // A held high after the short mirror case exercises release and reset separately.
        if (input_level && esp_timer_get_time() - started_us >= reset_armed_after_us) {
            release_and_restart();
        }
        vTaskDelay(1);
    }
}
