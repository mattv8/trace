# Local Renode GPIO capture

Firmware Lab also has an integrated `renode-stm32f4` service profile for
`STM32F411CEU6` `.elf` and `.bin` images, running in the confined `emulator`
service. See the [Firmware Lab reference](firmware-lab.md#stm32f411ceu6) for
its upload and scenario limits. It is separate from the local CLI below.

This standalone adapter runs a **trusted local ELF**, not an API or MCP service. It uses a minimal STM32F4 platform built from Renode models and records digital PA5 output transitions. The JSON result has `target`, `events` (`time_ms`, `pin`, `level`), and `limitations`. Times are virtual simulation times, not wall-clock or measured hardware timing.

## Run the included fixture

Prerequisites: Python 3 and Clang with ARM support and LLD. For Docker mode, also install Docker and pull the official image separately (`docker pull --platform linux/amd64 antmicro/renode:1.16.1`); the adapter refuses automatic pulls. Execute from a directory shared with the Docker daemon and writable by the current user:

```sh
mkdir -p .sessions/lab
clang --target=arm-none-eabi -mcpu=cortex-m4 -mthumb -nostdlib -fuse-ld=lld \
  -Wl,-T,tools/renode/fixture/link.ld tools/renode/fixture/blink.c \
  -o .sessions/lab/blink.elf
python3 tools/renode/adapter.py .sessions/lab/blink.elf --duration-ms 10
```

The adapter copies the ELF, platform and capture script to a temporary directory under the current directory, mounts only that directory read-only, and removes it afterward. Docker runs without network access, with CPU, memory and process limits. The virtual run is limited to 0–1000 ms, exclusive of zero; a 60-second host timeout forcibly removes the named container. Captures exceeding 10,000 transitions fail instead of silently truncating. The ELF must target the provided minimal STM32F4 model. An empty event list means no PA5 transitions were observed, not necessarily that firmware is correct.

### Native macOS alternative

If an official macOS Renode executable is available locally, pass its absolute path instead of using Docker:

```sh
python3 tools/renode/adapter.py .sessions/lab/blink.elf --duration-ms 10 \
  --renode-native "/absolute/path/to/Renode.app/Contents/MacOS/renode"
```

Native mode executes the specified binary on the host, with the same virtual-duration limit, 60-second timeout and event cap. It runs in temporary scratch and kills the process group on timeout, but **does not provide Docker's network, filesystem or resource isolation**. Only use a trusted Renode binary and trusted local firmware. The supplied minimal platform has no network devices or remote asset references. The path above is an example; replace it with the installed or mounted executable.

To run unit tests and the optional real emulator test:

```sh
.venv/bin/pytest -q tools/renode/test_adapter.py
TRACE_RENODE_TEST=1 .venv/bin/pytest -q tools/renode/test_adapter.py
TRACE_RENODE_NATIVE="/absolute/path/to/Renode.app/Contents/MacOS/renode" \
  .venv/bin/pytest -q tools/renode/test_adapter.py
```

## Scope and limitations

The bundled fixture configures PA5 as an output and repeatedly sets and resets it through STM32 GPIO registers. The minimal platform omits most STM32 peripherals. The adapter was tested end-to-end with native macOS ARM Renode 1.17.1 and the fixture, producing alternating high/low events at 0–9 ms. Virtual timestamps were quantized to 1 ms in that run, so do not use them to infer sub-millisecond pulse durations.

The official 1.16.1 Docker image failed during startup under this machine's ARM Colima x86 emulation; the Docker adapter integration remains unverified here. It needs verification on a compatible Docker host. This is a digital model, not a circuit or physical timing measurement. It does not simulate Trace hardware, analog voltages, connected devices, or ESP32 firmware. In particular, classic ESP32 and its RMT peripheral are unsupported; this adapter must not be used to claim coverage of RMT or of an ESP32 board. Other GPIO pins and targets are not captured. Docker mode disables networking during the run; native mode does not enforce that restriction. Docker isolation is not a guarantee against malicious firmware or emulator vulnerabilities: run trusted inputs only.
