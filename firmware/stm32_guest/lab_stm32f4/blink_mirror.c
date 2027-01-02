/*
 * STM32F411CEU6 guest fixture for the Renode lab.
 *
 * Mirrors PB0 onto PA5, prints UART1 lines on PA9, and performs a software
 * reset after PB0 has been held high past 11 s of uptime.
 */
#include <stdint.h>

#define REG32(address) (*(volatile uint32_t *)(address))

#define RCC_AHB1ENR REG32(0x40023830u)
#define RCC_APB2ENR REG32(0x40023844u)
#define RCC_AHB1ENR_GPIOAEN (1u << 0)
#define RCC_AHB1ENR_GPIOBEN (1u << 1)
#define RCC_APB2ENR_USART1EN (1u << 4)

#define GPIOA_MODER REG32(0x40020000u)
#define GPIOA_ODR REG32(0x40020014u)
#define GPIOA_BSRR REG32(0x40020018u)
#define GPIOA_AFRH REG32(0x40020024u)
#define GPIOB_MODER REG32(0x40020400u)
#define GPIOB_IDR REG32(0x40020410u)

#define USART1_SR REG32(0x40011000u)
#define USART1_DR REG32(0x40011004u)
#define USART1_BRR REG32(0x40011008u)
#define USART1_CR1 REG32(0x4001100Cu)
#define USART_SR_TXE (1u << 7)
#define USART_CR1_TE (1u << 3)
#define USART_CR1_UE (1u << 13)
#define USART1_BRR_115200_AT_16MHZ 139u

#define SYST_CSR REG32(0xE000E010u)
#define SYST_RVR REG32(0xE000E014u)
#define SYST_CVR REG32(0xE000E018u)
#define SYST_CSR_ENABLE_TICKINT_CLKSOURCE 0x7u
#define SYSTICK_RELOAD_1MS_AT_16MHZ (16000u - 1u)

#define SCB_AIRCR REG32(0xE000ED0Cu)
#define SCB_AIRCR_SYSRESETREQ_VECTKEY 0x05FA0004u

#define PA5_PIN 5u
#define PA9_PIN 9u
#define PB0_PIN 0u
#define PA9_AF7 7u
#define PIN_MODE_INPUT 0u
#define PIN_MODE_OUTPUT 1u
#define PIN_MODE_ALTERNATE 2u
#define PIN_MODE_MASK 3u

#define RELEASE_AT_MS 11000u
#define RESET_AT_MS 11500u

extern char _estack[];
extern uint32_t _sidata[];
extern uint32_t _sdata[];
extern uint32_t _edata[];
extern uint32_t _sbss[];
extern uint32_t _ebss[];

static volatile uint32_t elapsed_ms;

void Reset_Handler(void);
void SysTick_Handler(void);
static void Default_Handler(void);

__attribute__((section(".isr_vector"), used))
const void *const vector_table[] = {
    (void *)_estack,
    (void *)Reset_Handler,
    (void *)Default_Handler,
    (void *)Default_Handler,
    (void *)Default_Handler,
    (void *)Default_Handler,
    (void *)Default_Handler,
    0,
    0,
    0,
    0,
    (void *)Default_Handler,
    (void *)Default_Handler,
    0,
    (void *)Default_Handler,
    (void *)SysTick_Handler,
};

static void Default_Handler(void)
{
    for (;;) {
    }
}

static void copy_data_section(void)
{
    const uint32_t words = (uint32_t)(((uintptr_t)_edata - (uintptr_t)_sdata) / 4u);
    volatile uint32_t *destination = _sdata;
    volatile const uint32_t *source = _sidata;

    for (uint32_t index = 0; index < words; ++index) {
        destination[index] = source[index];
    }
}

static void zero_bss_section(void)
{
    const uint32_t words = (uint32_t)(((uintptr_t)_ebss - (uintptr_t)_sbss) / 4u);
    volatile uint32_t *bss = _sbss;

    for (uint32_t index = 0; index < words; ++index) {
        bss[index] = 0u;
    }
}

static void enable_peripheral_clocks(void)
{
    RCC_AHB1ENR |= RCC_AHB1ENR_GPIOAEN | RCC_AHB1ENR_GPIOBEN;
    RCC_APB2ENR |= RCC_APB2ENR_USART1EN;
}

static void set_pin_mode(volatile uint32_t *moder, uint32_t pin, uint32_t mode)
{
    const uint32_t shift = pin * 2u;

    *moder = (*moder & ~(PIN_MODE_MASK << shift)) | (mode << shift);
}

static void configure_uart_pin(void)
{
    const uint32_t af_shift = (PA9_PIN - 8u) * 4u;

    set_pin_mode(&GPIOA_MODER, PA9_PIN, PIN_MODE_ALTERNATE);
    GPIOA_AFRH = (GPIOA_AFRH & ~(0xFu << af_shift)) | (PA9_AF7 << af_shift);
}

static void configure_uart(void)
{
    configure_uart_pin();
    USART1_BRR = USART1_BRR_115200_AT_16MHZ;
    USART1_CR1 = USART_CR1_UE | USART_CR1_TE;
}

static void uart_write(const char *text)
{
    for (; *text != '\0'; ++text) {
        while ((USART1_SR & USART_SR_TXE) == 0u) {
        }
        USART1_DR = (uint32_t)(unsigned char)*text;
    }
}

static void configure_mirror_pins(void)
{
    GPIOA_ODR &= ~(1u << PA5_PIN);
    set_pin_mode(&GPIOA_MODER, PA5_PIN, PIN_MODE_OUTPUT);
    set_pin_mode(&GPIOB_MODER, PB0_PIN, PIN_MODE_INPUT);
}

static void start_systick_1ms(void)
{
    SYST_RVR = SYSTICK_RELOAD_1MS_AT_16MHZ;
    SYST_CVR = 0u;
    SYST_CSR = SYST_CSR_ENABLE_TICKINT_CLKSOURCE;
}

static uint32_t read_pb0(void)
{
    return (GPIOB_IDR >> PB0_PIN) & 1u;
}

static void drive_pa5(uint32_t high)
{
    if (high != 0u) {
        GPIOA_BSRR = 1u << PA5_PIN;
    } else {
        GPIOA_BSRR = 1u << (PA5_PIN + 16u);
    }
}

static void wait_until_ms(uint32_t deadline_ms)
{
    while (elapsed_ms < deadline_ms) {
        __asm volatile("wfi");
    }
}

static void release_and_software_reset(void)
{
    set_pin_mode(&GPIOA_MODER, PA5_PIN, PIN_MODE_INPUT);
    uart_write("STM32F4 PA5 RELEASED\n");
    wait_until_ms(RESET_AT_MS);
    uart_write("STM32F4 SOFTWARE RESET\n");
    SCB_AIRCR = SCB_AIRCR_SYSRESETREQ_VECTKEY;
    for (;;) {
    }
}

static void mirror_pb0_to_pa5_forever(void)
{
    uint32_t previous_level = 0u;

    for (;;) {
        const uint32_t level = read_pb0();

        if (level != previous_level) {
            previous_level = level;
            drive_pa5(level);
            uart_write(level != 0u ? "STM32F4 PA5 HIGH\n" : "STM32F4 PA5 LOW\n");
        }
        if (level != 0u && elapsed_ms >= RELEASE_AT_MS) {
            release_and_software_reset();
        }
        __asm volatile("wfi");
    }
}

void SysTick_Handler(void)
{
    ++elapsed_ms;
}

void Reset_Handler(void)
{
    copy_data_section();
    zero_bss_section();
    enable_peripheral_clocks();
    configure_uart();
    configure_mirror_pins();
    start_systick_1ms();
    uart_write("STM32F4 APP READY\n");
    mirror_pb0_to_pa5_forever();
}
