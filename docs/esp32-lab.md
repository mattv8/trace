# Local ESP32 firmware smoke test

`python -m tracecad.lab_firmware` is an explicitly invoked local tool, not a
web or MCP firmware execution service. Use only firmware and an Espressif
QEMU executable you trust. A generic QEMU may lack the `esp32` machine;
download releases only from trusted sources and verify their checksums against
Espressif's ESP-IDF `tools/tools.json` metadata.

For an ESP32 image with a 4 MiB flash layout, run:

```sh
uv run python -m tracecad.lab_firmware \
  --qemu /path/to/qemu-system-xtensa \
  --bootloader /path/to/bootloader.bin \
  --partitions /path/to/partitions.bin \
  --firmware /path/to/firmware.bin \
  --seconds 5
```

Images are read only, assembled at offsets `0x1000`, `0x8000`, and `0x10000`
in a temporary 4 MiB flash file, and removed afterward. Inputs must fit those
regions; this is not a general flash-layout detector. The process has a
maximum 30-second runtime and 64 KiB output limit. Its environment omits
inherited credentials, and QEMU is configured with no network interface.
The runner holds QEMU’s input pipe open without sending input, because the
Espressif emulator can lose UART output on immediate input EOF. The process
is **not an OS sandbox**: a malicious executable or emulator exploit can still
access host resources or network.
No serial output is retained or returned. The JSON result gives byte count,
termination reason, exit code, and two observations. `bootloader_marker`
means the ESP32 ROM announced an entry address matching the bootloader
image header, not that the bootloader completed. `application_marker` means
output contained `app_main`; it can be false when firmware does not log it,
and true is not proof of correct execution. A timeout is not necessarily a
failure, nor is an exit code of zero proof of firmware success.

For the garage firmware, `--flash-profile esp32-issi-16m` selects QEMU's
ISSI flash model while preserving the 4 MiB input layout. The default
GigaDevice model failed the ESP-IDF Quad Enable readback. With ISSI, the
unmodified firmware reached relay initialization and then faulted during
Wi-Fi PHY startup. The [controller fixture](../firmware/esp32_guest/README.md)
exercises the pulse commands separately. Its timer mock passed; the native
RMT driver timed out on all three channels. Neither run qualifies the board.

The emulator does not validate physical ESP32 hardware, attached peripherals,
Wi-Fi behavior, electrical characteristics, or real-time timing. Backend
discovery reports executable presence on PATH only, not whether a generic QEMU
supports ESP32 or whether any simulator accurately models a given design.
