#include <stdint.h>

#define RCC_AHB1ENR (*(volatile uint32_t *)0x40023830)
#define GPIOA_MODER (*(volatile uint32_t *)0x40020000)
#define GPIOA_BSRR (*(volatile uint32_t *)0x40020018)

void reset_handler(void);
extern unsigned long stack_top;
__attribute__((section(".vectors"), used))
const void *vectors[] = { &stack_top, reset_handler };

void reset_handler(void) {
    RCC_AHB1ENR |= 1;
    GPIOA_MODER = (GPIOA_MODER & ~(3u << 10)) | (1u << 10);
    while (1) {
        GPIOA_BSRR = 1u << 5;
        for (volatile unsigned int i = 0; i < 10000; ++i) {}
        GPIOA_BSRR = 1u << 21;
        for (volatile unsigned int i = 0; i < 10000; ++i) {}
    }
}
