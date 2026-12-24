# RMT streaming diagnostic

This standalone PlatformIO project is an emulator diagnostic, not product
firmware or evidence about physical hardware.

ESP-IDF's RMT driver sends more than one 64-item memory block by refilling half
of the block while the other half goes out. This guest sends such frames with
the unmodified driver, on two channels, and `run.py` compares every edge on the
pads with a calculation made on the host.

## Frames

Channel 3 drives GPIO18, idle low, with 25 ns ticks. Channel 4 drives GPIO19,
idle high, with 1 µs ticks. An item is two levels with a duration each.

| Frame | Pad | Items | Content |
|---|---|---|---|
| `strip` | GPIO18 | 480 | An addressable-LED frame of 60 bytes, `(37 i + 11) mod 256`, most significant bit first. A 0 is 16 ticks high and 34 low, a 1 is 32 high and 18 low. The driver calls the guest's translator at every refill. |
| `ramp` | GPIO18 | 63, 64, 65, 96, 128, 200 | Item `i` is `40 + i` ticks high and `240 - i` low, so a lost, repeated or moved item shows. The lengths cover each way a refill can end. |
| `remote` | GPIO19 | 102 | Three NEC messages as an infrared receiver gives them, a mark being low: 9000 and 4500 µs; 32 bits of `0x10EF8877 xor (m 0x01010101)`, least significant first, 560 µs and 560 or 1690 µs; 560 and 20000 µs. |
| `both` | both | 782 | `remote`, with `strip` and the ramp of 200 items sent meanwhile. They start 66 ms after it, so that its first refill, at 66.3 ms, falls among theirs. |

After each frame the guest prints `LAB_RMT_STREAM <frame> <items> <result>
<interrupts>`, and `LAB_RMT_STREAM DONE` at the end. The result is the driver's
`esp_err_t`. The interrupts are counted by a wrapper around the handler that the
driver registers. The driver takes one for every 32 items sent and one for the end
of the frame, or a single one when the two coincide. In `both`, the channels may also
share one when their events are less than 40 µs apart, the time of 32 items of `strip`.

## Run it

Build the emulator image as `docs/esp32-lab.md` describes, and the guest with
PlatformIO. Then, from the repository root:

```sh
pio run -d firmware/esp32_guest/lab_rmt_stream -e lab-rmt-stream -e lab-rmt-stream-negative
uv run python firmware/esp32_guest/lab_rmt_stream/run.py \
  --image trace-emulator:local \
  --build firmware/esp32_guest/lab_rmt_stream/.pio/build/lab-rmt-stream
```

`run.py` runs the guest three times, or as often as `--runs` says. It prints one
JSON line for each run, and exits with 1 at the first run that has an edge missing,
added, inverted or 25 ns off, frames that do not follow or overlap each other as
stated above, a frame with another number of interrupts, or an unmodelled record,
and when the runs differ. `max_error_ns` is the largest distance of an edge from its
calculated time, counted from the first edge of its frame. The emulator's
instruction clock adds up to 7 ns.

The environment `lab-rmt-stream-negative` builds transmissions that do not go as
planned, and `run.py` must refuse it:

- `past-stop-word`: the stop word is replaced while the frame is sent, so the
  transmitter runs into memory that nobody wrote, and GPIO19 reads unknown.
- `late-refill`: the interrupt is held off for 600 µs, so the refills come too late.
- `stopped`: `rmt_tx_stop` in the middle of a frame. The item being sent is
  completed. The chip may send one more, so the emulator reports the stop. The frame
  `after-stop` is complete again.
