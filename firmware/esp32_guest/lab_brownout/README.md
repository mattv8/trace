# Brown-out diagnostic

This standalone PlatformIO project is an emulator diagnostic, not product
firmware or evidence about physical hardware.

It enables the ESP32's brown-out detector at a chosen level through ESP-IDF's
driver interface (`brownout_hal_config`) and keeps ESP-IDF's own interrupt
handler. `run.py` runs it under scripted supplies and compares what happens with
what each case states.

## Pins

| Pin | Direction | Meaning |
|---|---|---|
| GPIO4 | out | Toggles every 10 ms while the loop runs |
| GPIO16 | out | High while a flash sector is erased, written and read back |
| GPIO17 | out | High while the last WiFi scan heard the access point |
| GPIO18, 19, 21 | in | Threshold code of the detector, bit 0 first: 0 is 2.43 V and 7 is 2.80 V |
| GPIO22 | in | High: the detector resets the chip itself, without an interrupt |
| GPIO13 | in | High: no reset and no interrupt; the loop reads the detector |
| GPIO14 | in | High: scan for access points, again and again |
| GPIO23 | in | A rising edge asks for one flash write |

GPIO13 to 22 are read once at every start. A pin that the script does not name is
low.

It prints `LAB_BROWNOUT START <n> reason=<reset reason>` and `LAB_BROWNOUT READY
level=<code> <action>` at every start, and `DETECTED` and `WRITE` lines later. The
counter `<n>` is in the RTC memory: it survives a restart and a reset by the
detector, and starts again after a power cycle.

## Run it

Build the emulator image as `docs/esp32-lab.md` describes, and the guest with
PlatformIO. Then, from the repository root:

```sh
pio run -d firmware/esp32_guest/lab_brownout
uv run python firmware/esp32_guest/lab_brownout/run.py \
  --image trace-emulator:local \
  --build firmware/esp32_guest/lab_brownout/.pio/build/lab-brownout --runs 3
```

`run.py` prints one JSON line for each case, and exits with 1 if a case shows
something else than it states or if its runs differ. A case states the reset
reasons that the guest prints, the resets, the detector's output with its
threshold code, the blocks that report something unmodelled, and the states of
GPIO17. `docs/esp32-lab.md` and the
[emulator's README](../../../tools/esp32/qemu/README.md#patch-0021-the-brown-out-detector)
describe the script lines and the records.

## What the cases show

- A dip trips the detector 1 mV below a level, and not at the level, for all eight
  levels. The same dip restarts the chip at one level and leaves it alone at another.
- ESP-IDF's handler prints its message and restarts the chip with CPU resets. These do
  not touch the pads: an output stays as it was until the firmware sets it up again. The
  detector's own reset and a power cycle release every pad.
- A supply that stays low restarts the chip in a loop, before `setup()` runs. Boards on a
  weak supply do the same.
- With the radio's power off no scan hears the access point. After a restart it does;
  without one the model reports that it does not know.
- A dip in a flash write is reported, because the emulated flash finishes at once and a real
  one does not. The first start formats the NVS partition, which counts as such a write.
