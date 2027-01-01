# ESP32-C6 Firmware Lab fixture

Use PlatformIO Core `6.1.18` and build the ESP-IDF guest from the repository root:

```sh
pio run -d firmware/esp32_guest/lab_c6 -e lab-c6
```

The build produces `bootloader.bin`, `partitions.bin`, and `firmware.bin` in
`firmware/esp32_guest/lab_c6/.pio/build/lab-c6/`. In a 4 MiB flash image, the
bootloader starts at `0x0`, the partition table at `0x8000`, and the factory app
at the offset in the partition table (`0x10000` with the default layout).

The guest drives GPIO3 low and prints `C6 APP READY` on UART0. It samples GPIO2
and reports GPIO3 transitions as `C6 GPIO3 HIGH` and `C6 GPIO3 LOW`. In a
separate longer run, hold GPIO2 high past 11 seconds of app uptime to exercise
output release and software restart. The guest prints `C6 GPIO3 RELEASED` when
it disables the output and `C6 SOFTWARE RESET` 500 ms later as it restarts.

This is an emulator fixture. Its runs do not measure physical hardware.
