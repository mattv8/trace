# STM32F411CEU6 Firmware Lab fixture

This is an emulated test fixture for the Renode lab. Its runs do not measure
physical hardware.

Build from the repository root. The build needs `clang` with the
`arm-none-eabi` target and `ld.lld` on `PATH`; no `llvm-objcopy` is required:

```sh
uv run python firmware/stm32_guest/lab_stm32f4/build.py .sessions/stm32f4-fixture
```

This writes `firmware.elf` and `firmware.bin` to the given directory. The
`.bin` is the flash image at `0x08000000`, built from the ELF's loadable flash
segments, with erased bytes (`0xFF`) filling any gaps.

The guest prints `STM32F4 APP READY` on USART1 TX (PA9, 115200 baud, 16 MHz
HSI) and mirrors PB0 onto PA5:

- `STM32F4 PA5 HIGH` when PB0 goes high, and `STM32F4 PA5 LOW` when it goes low.
- If PB0 is still high at 11 s of app uptime, the guest releases PA5 and prints
  `STM32F4 PA5 RELEASED`.
- At 11.5 s it prints `STM32F4 SOFTWARE RESET` and requests a system reset.
