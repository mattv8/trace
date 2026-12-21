# Offline ESP32 controller regression fixture

This is a **trusted local-only** test, not a hosted firmware execution service or
security sandbox. It links the adjacent garage controller unchanged into a
separate Arduino application. Do not provide credentials, access hardware, or
attach a network. Use an OS-level network-denied environment for the build and
run: PlatformIO may otherwise download packages. Prime its local cache before
disconnecting; a missing package is a failure, not permission to download it.
The pinned fixture uses PlatformIO espressif32 6.12.0, Arduino 2.0.17 and
ESP-IDF 4.4.7. Install these and QEMU locally through trusted means.

The upstream `garage-door-opener` controller is MIT licensed, copyright
2026-present mattv8; its `LICENSE` accompanies its source in that repository.
No upstream source or binary is distributed here. Do not change it for this
test; the copies below are disposable build inputs.

From the Trace root, with networking disabled, choose a scratch directory and
the pre-existing PlatformIO core and executable (never a production device):

```sh
S="$PWD/.sessions/package/esp"
APP="$PWD/../garage-door-opener"
G="$S/guest-build"
mkdir -p "$G/src"
cp firmware/esp32_guest/platformio.ini "$G/"
cp firmware/esp32_guest/src/*.cpp "$G/src/"
for f in relay_controller.cpp relay_controller.h pulse_state.h; do
  cp "$APP/src/control/$f" "$G/src/$f"
  cmp "$APP/src/control/$f" "$G/src/$f" || exit 1
done
shasum -a 256 "$G/src/"{relay_controller.cpp,relay_controller.h,pulse_state.h}
HOME="$S" PLATFORMIO_CORE_DIR="$S/pio-core" PLATFORMIO_SETTING_ENABLE_TELEMETRY=no \
  PLATFORMIO_SETTING_CHECK_PLATFORMIO_INTERVAL=0 PLATFORMIO_SETTING_CHECK_PLATFORMS_INTERVAL=0 \
  "$APP/.sessions/production/venv/bin/pio" run -d "$G" -e native-rmt -e timed-fake-rmt
Q="$PWD/.sessions/lab/qemu/bin/qemu-system-xtensa"
PYTHONPATH="$PWD" .venv/bin/python firmware/esp32_guest/run.py --qemu "$Q" --target timed-fake-rmt --build "$G/.pio/build/timed-fake-rmt"
PYTHONPATH="$PWD" .venv/bin/python firmware/esp32_guest/run.py --qemu "$Q" --target native-rmt --build "$G/.pio/build/native-rmt"
```

Paths are examples; use your own pre-populated local cache. Record the hashes,
controller revision and tool versions with results. The timed target should
pass; native measurement is unsupported and the native target always fails.
The compiled guest target marker must occur exactly once and match `--target`;
the command-line target alone cannot identify the evidence.

The explicit ISSI 16 MiB backing selects QEMU's flash model; the input firmware
remains limited to the original 4 MiB layout. It does **not** change the board
flash size. A 4 MiB QEMU model can fail before application entry due to its
GigaDevice status-register implementation. The full, unmodified application
may instead reach `app_main` at 16 MiB and then fail in Wi-Fi PHY initialization;
that PHY failure is separate from this controller-only fixture.

The fixture deliberately replaces five RMT calls with a guest-timer model. Its
logical transitions and clock timestamps are not GPIO, RMT peripheral, ISR,
electrical, or physical timing measurements. It intentionally calls `resume`
as isolated stimulus, not as production authentication or boot policy.
Bootloader and `app_main` markers are hints, not healthy completion. `pass`
requires the fixture's own complete unique protocol and timing checks, not
merely boot markers. Serial output is discarded. Real-device and electrical
validation remain necessary; this result cannot qualify a board for release.
