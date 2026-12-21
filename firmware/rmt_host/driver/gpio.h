#pragma once
using gpio_num_t = int;
constexpr int GPIO_NUM_25 = 25, GPIO_NUM_27 = 27, GPIO_NUM_32 = 32;
constexpr int GPIO_MODE_OUTPUT = 1;
int gpio_set_level(gpio_num_t pin, int level);
int gpio_set_direction(gpio_num_t pin, int direction);
